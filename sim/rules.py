"""Unqualified observation-only heuristic for the synthetic rover profile."""

import argparse
import hashlib
import json
import math
from dataclasses import asdict, dataclass, replace
from pathlib import Path

import numpy as np

from interface.protocol import (
    RULES_CATALOGUE_VERSION,
    RULES_QUESTIONS,
    Answer,
    Decision,
    Status,
    decode_decision,
    decode_state,
    encode_state,
)
from sim.labels import stopping_envelope, validate_observation
from sim.rover import (
    Config,
    RoverEnv,
    integrate,
    make_scenario,
    state_from_observation,
    tof_directions,
    write_episode,
)

RULES_MEMORY_CAPACITY = 32
RULES_MEMORY_TTL_TICKS = 32
_MEMORY_MAX_RANGE_M = 1.6
_MEMORY_MIN_X_M = -0.60
_MEMORY_MERGE_DIST_SQ = 0.08 * 0.08


class RuleMemory:
    """Caller-owned, fixed-capacity body-frame flank obstacle memory.

    Mirrors ``mc_v0_rules_memory`` in ``firmware/include/micro_classifier_rules.h``
    bit-for-bit in binary64.
    """

    __slots__ = (
        "count",
        "initialized",
        "last_ref_tick",
        "last_seen_tick",
        "last_tick",
        "x",
        "y",
    )

    def __init__(self):
        self.x = [0.0] * RULES_MEMORY_CAPACITY
        self.y = [0.0] * RULES_MEMORY_CAPACITY
        self.last_seen_tick = [0] * RULES_MEMORY_CAPACITY
        self.count = 0
        self.last_tick = 0
        self.last_ref_tick = 0
        self.initialized = False

    def reset(self):
        self.x = [0.0] * RULES_MEMORY_CAPACITY
        self.y = [0.0] * RULES_MEMORY_CAPACITY
        self.last_seen_tick = [0] * RULES_MEMORY_CAPACITY
        self.count = 0
        self.last_tick = 0
        self.last_ref_tick = 0
        self.initialized = False


@dataclass(frozen=True)
class RuleSettings:
    floor_band_m: float = 0.03
    max_age_s: float | None = None
    register_motion: bool = False

    def __post_init__(self):
        if type(self.register_motion) is not bool:
            raise ValueError("motion registration must be an explicit boolean")
        for value in (self.floor_band_m, self.max_age_s):
            if value is None and self.max_age_s is None:
                continue
            try:
                valid = (
                    type(value) in (int, float) and math.isfinite(value) and value >= 0
                )
            except OverflowError:
                valid = False
            if not valid:
                raise ValueError("rule settings must be finite nonnegative numbers")
        if self.floor_band_m is None:
            raise ValueError("floor band is required")


def _registered_motion(observation, config):
    tick, captured = observation["tick"], observation["tof_sample_tick"]
    age_ticks = tick - captured
    if (
        config.odometry_latency_ticks
        or observation.get("ego_sample_tick", tick) != tick
        or age_ticks >= config.history_ticks
        or not math.isclose(
            observation["time_s"], tick * config.dt, rel_tol=1e-6, abs_tol=1e-9
        )
    ):
        raise ValueError("registration requires synchronous visible motion history")
    history = np.asarray(observation["history_ego"])
    valid = np.asarray(observation["history_valid"])
    if (
        history.shape != (config.history_ticks, 4)
        or history.dtype.kind not in "iuf"
        or not np.isfinite(history).all()
        or valid.shape != (config.history_ticks,)
        or valid.dtype.kind != "b"
        or not valid[-(age_ticks + 1) :].all()
        or not np.array_equal(history[-1], observation["ego"])
    ):
        raise ValueError("registration history is incomplete or inconsistent")
    motion = history[len(history) - age_ticks :]
    speed_limit = max(config.max_speed, float(np.float32(config.max_speed)))
    turn_limit = max(config.max_turn_rate, float(np.float32(config.max_turn_rate)))
    if (
        (motion[:, 0] < 0).any()
        or (motion[:, 0] > speed_limit).any()
        or (np.abs(motion[:, 1]) > turn_limit).any()
    ):
        raise ValueError("registration motion exceeds the simulated domain")
    position, yaw = np.zeros(2), 0.0
    for sample in motion:
        position, yaw = integrate(
            position, yaw, float(sample[0]), float(sample[1]), config.dt
        )
    return position, yaw


def _registered_columns(observation, config, rays, supported, obstacles):
    position, yaw = _registered_motion(observation, config)
    cosine, sine = math.cos(yaw), math.sin(yaw)
    points = np.asarray(observation["tof_m"])[..., None] * rays[..., :2]
    current = (points - position) @ np.array([[cosine, -sine], [sine, cosine]])
    distances = np.linalg.norm(current, axis=-1)
    bearings = np.arctan2(current[..., 1], current[..., 0])
    half_view = config.field_of_view / 2
    usable = supported & (distances > 0) & (np.abs(bearings) <= half_view + 1e-12)
    columns = np.rint((half_view - bearings) * 7 / config.field_of_view).astype(int)
    columns = np.clip(columns, 0, 7)
    if not np.bincount(columns[usable], minlength=8).all():
        raise ValueError("registered returns do not support every current column")
    clearances = np.full(8, config.max_range)
    selected = usable & obstacles
    np.minimum.at(clearances, columns[selected], distances[selected])
    return clearances


def _registered_points(observation, config, rays, supported, obstacles):
    position, yaw = _registered_motion(observation, config)
    cosine, sine = math.cos(yaw), math.sin(yaw)
    points = np.asarray(observation["tof_m"])[..., None] * rays[..., :2]
    current = (points - position) @ np.array([[cosine, -sine], [sine, cosine]])
    distances = np.linalg.norm(current, axis=-1)
    bearings = np.arctan2(current[..., 1], current[..., 0])
    half_view = config.field_of_view / 2
    usable = supported & (distances > 0) & (np.abs(bearings) <= half_view + 1e-12)
    columns = np.rint((half_view - bearings) * 7 / config.field_of_view).astype(int)
    columns = np.clip(columns, 0, 7)
    if not np.bincount(columns[usable], minlength=8).all():
        raise ValueError("registered returns do not support every current column")
    clearances = np.full(8, config.max_range)
    selected = usable & obstacles
    np.minimum.at(clearances, columns[selected], distances[selected])
    return current[obstacles], clearances


def _floor_band(rays, config, settings):
    noise_band = np.minimum(
        0.9 * config.tof_mount_height,
        4.5 * config.noise_std * np.abs(rays[..., 2]),
    )
    return np.maximum(settings.floor_band_m, noise_band)


def _historical_blindspot_with_ticks(
    observation, config, rays, settings, floor_band=None
):
    """Project valid historical obstacle points and capture ticks outside current FOV."""
    if floor_band is None:
        floor_band = _floor_band(rays, config, settings)
    empty_pts = np.empty((0, 2), dtype=np.float64)
    empty_ticks = []
    ego_sample_tick = observation.get("ego_sample_tick", observation["tick"])
    if (
        type(ego_sample_tick) is not int
        or not 0 <= ego_sample_tick <= observation["tick"]
    ):
        return empty_pts, empty_ticks
    ego_lag_ticks = observation["tick"] - ego_sample_tick
    if not all(
        key in observation
        for key in ("history_ego", "history_tof_m", "history_tof_valid", "history_valid")
    ):
        return empty_pts, empty_ticks
    history_ego = np.asarray(observation["history_ego"])
    history_tof = np.asarray(observation["history_tof_m"])
    history_tof_valid = np.asarray(observation["history_tof_valid"])
    history_valid = np.asarray(observation["history_valid"])
    n = config.history_ticks
    if (
        history_ego.shape != (n, 4)
        or history_ego.dtype.kind not in "iuf"
        or not np.isfinite(history_ego).all()
        or history_tof.shape != (n, 8, 8)
        or history_tof.dtype.kind not in "iuf"
        or not np.isfinite(history_tof).all()
        or history_tof_valid.shape != (n, 8, 8)
        or history_tof_valid.dtype.kind != "b"
        or history_valid.shape != (n,)
        or history_valid.dtype.kind != "b"
        or not history_valid[-1]
        or not np.array_equal(history_ego[-1], observation["ego"])
        or not np.array_equal(history_tof[-1], observation["tof_m"])
        or not np.array_equal(history_tof_valid[-1], observation["tof_valid"])
    ):
        return empty_pts, empty_ticks
    speed_limit = max(config.max_speed, float(np.float32(config.max_speed)))
    turn_limit = max(config.max_turn_rate, float(np.float32(config.max_turn_rate)))
    valid_ego = history_ego[history_valid]
    if (
        (valid_ego[:, 0] < 0).any()
        or (valid_ego[:, 0] > speed_limit).any()
        or (np.abs(valid_ego[:, 1]) > turn_limit).any()
    ):
        return empty_pts, empty_ticks
    first_valid = int(np.argmax(history_valid))
    if not history_valid[first_valid:].all():
        return empty_pts, empty_ticks

    age_ticks = observation["tick"] - observation["tof_sample_tick"]
    ref_slot = (n - 1) if settings.register_motion else (n - 1 - age_ticks)
    if ref_slot <= first_valid:
        return empty_pts, empty_ticks

    rel_pos = {}
    rel_yaw = {}
    for start in range(first_valid, ref_slot + 1):
        pos, yaw = np.zeros(2), 0.0
        for step_index in range(start + 1, ref_slot + 1):
            ego_slot = min(n - 1, step_index + ego_lag_ticks)
            sample = history_ego[ego_slot]
            pos, yaw = integrate(pos, yaw, float(sample[0]), float(sample[1]), config.dt)
        rel_pos[start] = pos
        rel_yaw[start] = yaw

    half_view = config.field_of_view / 2
    tick = observation["tick"]
    collected = []
    collected_ticks = []
    for slot in range(first_valid, n - 1):
        if (
            slot > first_valid
            and np.array_equal(history_tof[slot], history_tof[slot - 1])
            and np.array_equal(history_tof_valid[slot], history_tof_valid[slot - 1])
        ):
            continue
        capture_slot = max(first_valid, slot - config.latency_ticks)
        if capture_slot >= ref_slot:
            continue
        ranges_k = history_tof[slot]
        valid_k = history_tof_valid[slot]
        supported_k = valid_k & (ranges_k > 0) & (ranges_k < config.max_range)
        if not supported_k.any():
            continue
        heights_k = config.tof_mount_height + ranges_k * rays[..., 2]
        obstacles_k = supported_k & (heights_k > floor_band)
        if not obstacles_k.any():
            continue
        pos = rel_pos[capture_slot]
        yaw = rel_yaw[capture_slot]
        c_tot, s_tot = math.cos(yaw), math.sin(yaw)
        pts_k = ranges_k[obstacles_k, None] * rays[obstacles_k, :2]
        in_ref = (pts_k - pos) @ np.array([[c_tot, -s_tot], [s_tot, c_tot]])
        bearings = np.arctan2(in_ref[:, 1], in_ref[:, 0])
        dists = np.linalg.norm(in_ref, axis=-1)
        blind = (np.abs(bearings) > half_view - 1e-6) & (dists < config.max_range)
        if blind.any():
            selected = in_ref[blind]
            cap_back = (n - 1) - capture_slot
            cap_tick = max(0, tick - cap_back)
            collected.append(selected)
            collected_ticks.extend([cap_tick] * len(selected))
    if not collected:
        return empty_pts, empty_ticks
    return np.concatenate(collected, axis=0), collected_ticks


def _historical_blindspot_points(
    observation, config, rays, settings, floor_band=None
):
    """Project valid historical obstacle points that rotated outside the current FOV."""
    points, _ = _historical_blindspot_with_ticks(
        observation, config, rays, settings, floor_band
    )
    return points


def _history_ego_valid_for_memory(observation, config, start_slot):
    n = config.history_ticks
    if start_slot < 0 or start_slot >= n:
        return False
    history_ego = np.asarray(observation["history_ego"])
    history_valid = np.asarray(observation["history_valid"])
    if (
        history_ego.shape != (n, 4)
        or history_ego.dtype.kind not in "iuf"
        or not np.isfinite(history_ego).all()
        or history_valid.shape != (n,)
        or history_valid.dtype.kind != "b"
        or not history_valid[-1]
        or not np.array_equal(history_ego[-1], observation["ego"])
        or not history_valid[start_slot:].all()
    ):
        return False
    speed_limit = max(config.max_speed, float(np.float32(config.max_speed)))
    turn_limit = max(config.max_turn_rate, float(np.float32(config.max_turn_rate)))
    window = history_ego[start_slot:]
    return not (
        (window[:, 0] < 0).any()
        or (window[:, 0] > speed_limit).any()
        or (np.abs(window[:, 1]) > turn_limit).any()
    )


def _memory_prepare(memory, observation, ego, config, ref_tick):
    tick = observation["tick"]
    if (
        not memory.initialized
        or memory.count > RULES_MEMORY_CAPACITY
        or tick <= memory.last_tick
        or ref_tick < memory.last_ref_tick
    ):
        memory.reset()
        return

    delta_ref = ref_tick - memory.last_ref_tick
    px, py, pyaw = 0.0, 0.0, 0.0
    if delta_ref > 0:
        n = config.history_ticks
        oldest_step = memory.last_ref_tick + 1
        ego_sample_tick = observation.get("ego_sample_tick", tick)
        ego_lag_ticks = tick - ego_sample_tick
        has_history = all(
            key in observation
            for key in (
                "history_ego",
                "history_tof_m",
                "history_tof_valid",
                "history_valid",
            )
        )
        if has_history and len(observation["history_valid"]) == n:
            if tick < oldest_step:
                memory.reset()
                return
            offset = tick - oldest_step
            if offset >= n:
                memory.reset()
                return
            start_slot = (n - 1) - offset
            if not _history_ego_valid_for_memory(observation, config, start_slot):
                memory.reset()
                return
            history_ego = np.asarray(observation["history_ego"])
            pos = np.zeros(2, dtype=np.float64)
            for step_tick in range(oldest_step, ref_tick + 1):
                slot = (n - 1) - (tick - step_tick)
                ego_slot = min(n - 1, slot + ego_lag_ticks)
                pos, pyaw = integrate(
                    pos,
                    pyaw,
                    float(history_ego[ego_slot, 0]),
                    float(history_ego[ego_slot, 1]),
                    config.dt,
                )
            px, py = float(pos[0]), float(pos[1])
        elif not has_history and tick == memory.last_tick + 1 and delta_ref == 1:
            pos, pyaw = integrate(
                (0.0, 0.0), 0.0, float(ego[0]), float(ego[1]), config.dt
            )
            px, py = float(pos[0]), float(pos[1])
        else:
            memory.reset()
            return

    rc, rs = math.cos(pyaw), math.sin(pyaw)
    max_mem_range = min(config.max_range, _MEMORY_MAX_RANGE_M)
    half_view = config.field_of_view * 0.5
    out = 0
    for i in range(memory.count):
        ox = memory.x[i]
        oy = memory.y[i]
        seen = memory.last_seen_tick[i]
        if (
            not math.isfinite(ox)
            or not math.isfinite(oy)
            or ref_tick < seen
            or (ref_tick - seen) > RULES_MEMORY_TTL_TICKS
        ):
            continue
        nx, ny = ox, oy
        if delta_ref > 0:
            dx = ox - px
            dy = oy - py
            nx = dx * rc + dy * rs
            ny = -dx * rs + dy * rc
        dist = math.hypot(nx, ny)
        brg = math.atan2(ny, nx)
        if (
            not math.isfinite(dist)
            or not math.isfinite(brg)
            or dist >= max_mem_range
            or nx < _MEMORY_MIN_X_M
            or abs(brg) <= half_view - 1e-6
        ):
            continue
        memory.x[out] = nx
        memory.y[out] = ny
        memory.last_seen_tick[out] = seen
        out += 1
    memory.count = out


def _memory_insert(memory, nx, ny, seen_tick):
    best = RULES_MEMORY_CAPACITY
    best_sq = _MEMORY_MERGE_DIST_SQ
    for i in range(memory.count):
        dx = memory.x[i] - nx
        dy = memory.y[i] - ny
        dsq = dx * dx + dy * dy
        if dsq <= best_sq and (best == RULES_MEMORY_CAPACITY or dsq < best_sq):
            best = i
            best_sq = dsq
    if best < memory.count:
        if seen_tick >= memory.last_seen_tick[best]:
            memory.x[best] = nx
            memory.y[best] = ny
            memory.last_seen_tick[best] = seen_tick
        return
    if memory.count < RULES_MEMORY_CAPACITY:
        idx = memory.count
        memory.x[idx] = nx
        memory.y[idx] = ny
        memory.last_seen_tick[idx] = seen_tick
        memory.count = idx + 1
        return
    victim = 0
    oldest_seen = memory.last_seen_tick[0]
    farthest_sq = memory.x[0] * memory.x[0] + memory.y[0] * memory.y[0]
    for i in range(1, RULES_MEMORY_CAPACITY):
        s = memory.last_seen_tick[i]
        rsq = memory.x[i] * memory.x[i] + memory.y[i] * memory.y[i]
        if s < oldest_seen or (s == oldest_seen and rsq > farthest_sq):
            victim = i
            oldest_seen = s
            farthest_sq = rsq
    if seen_tick >= oldest_seen:
        memory.x[victim] = nx
        memory.y[victim] = ny
        memory.last_seen_tick[victim] = seen_tick


def _memory_ingest(
    memory, tick, ref_tick, config, obstacle_points, blindspot_points, blindspot_ticks
):
    max_mem_range = min(config.max_range, _MEMORY_MAX_RANGE_M)
    for point in obstacle_points:
        ox, oy = float(point[0]), float(point[1])
        if ox >= _MEMORY_MIN_X_M and math.hypot(ox, oy) < max_mem_range:
            _memory_insert(memory, ox, oy, ref_tick)
    for point, cap_tick in zip(blindspot_points, blindspot_ticks, strict=True):
        ox, oy = float(point[0]), float(point[1])
        if ox >= _MEMORY_MIN_X_M and math.hypot(ox, oy) < max_mem_range:
            _memory_insert(memory, ox, oy, cap_tick)
    memory.last_tick = tick
    memory.last_ref_tick = ref_tick
    memory.initialized = True


def _sweep_polyline(
    speed,
    current_turn,
    braking_turn,
    reaction_s,
    config,
    *,
    lookahead_m=0.0,
    lookahead_turn_s=0.35,
):
    """Build 2D body-frame polyline for reaction + braking (+ optional lookahead)."""
    points = [(0.0, 0.0)]
    x, y, yaw = 0.0, 0.0, 0.0
    v = float(speed)
    step_cap = 0.05
    if reaction_s > 0.0 and v > 0.0:
        count = max(1, math.ceil(reaction_s / step_cap))
        dt = reaction_s / count
        for _ in range(count):
            pos, yaw = integrate((x, y), yaw, v, current_turn, dt)
            x, y = float(pos[0]), float(pos[1])
            points.append((x, y))
    elif reaction_s > 0.0 and current_turn != 0.0:
        yaw = (yaw + current_turn * reaction_s + math.pi) % (2 * math.pi) - math.pi

    if lookahead_m <= 0.0:
        braking_s = v / config.acceleration
        if braking_s > 0.0:
            count = max(1, math.ceil(braking_s / step_cap))
            dt = braking_s / count
            for _ in range(count):
                v_mid = max(0.0, v - 0.5 * config.acceleration * dt)
                pos, yaw = integrate((x, y), yaw, v_mid, braking_turn, dt)
                x, y = float(pos[0]), float(pos[1])
                points.append((x, y))
                v = max(0.0, v - config.acceleration * dt)
        return np.asarray(points, dtype=np.float64)

    probe_speed = max(v, config.max_speed * 2 / 3)
    remaining = max(0.0, lookahead_m - v * reaction_s)
    if braking_turn != 0.0 and remaining > 0.0:
        turn_time = min(lookahead_turn_s, remaining / probe_speed)
        count = max(1, math.ceil(turn_time / step_cap))
        dt = turn_time / count
        for _ in range(count):
            pos, yaw = integrate((x, y), yaw, probe_speed, braking_turn, dt)
            x, y = float(pos[0]), float(pos[1])
            points.append((x, y))
        remaining = max(0.0, remaining - probe_speed * turn_time)
    if remaining > 0.0:
        straight_time = remaining / probe_speed
        count = max(1, math.ceil(straight_time / step_cap))
        dt = straight_time / count
        for _ in range(count):
            pos, yaw = integrate((x, y), yaw, probe_speed, 0.0, dt)
            x, y = float(pos[0]), float(pos[1])
            points.append((x, y))
    return np.asarray(points, dtype=np.float64)


def _polyline_clear(obstacle_points, polyline, clearance_radius):
    """Return True iff every observed 2D obstacle point stays outside the swept disk."""
    if obstacle_points.size == 0:
        return True
    radius_sq = clearance_radius * clearance_radius
    if len(polyline) == 1:
        delta = obstacle_points - polyline[0]
        return bool((np.sum(delta * delta, axis=-1) > radius_sq).all())
    starts = polyline[:-1]
    ends = polyline[1:]
    seg = ends - starts
    len_sq = np.sum(seg * seg, axis=-1)
    ap = obstacle_points[None, :, :] - starts[:, None, :]
    denom = np.where(len_sq > 0.0, len_sq, 1.0)[:, None]
    proj = np.clip(np.sum(ap * seg[:, None, :], axis=-1) / denom, 0.0, 1.0)
    proj = np.where(len_sq[:, None] > 0.0, proj, 0.0)
    closest = starts[:, None, :] + proj[..., None] * seg[:, None, :]
    diff = obstacle_points[None, :, :] - closest
    dist_sq = np.sum(diff * diff, axis=-1)
    return bool((dist_sq > radius_sq).all())


def decide(observation, *, config=None, settings=None, memory=None):
    """Return heuristic selections, not geometric labels or calibrated probabilities."""
    config = Config() if config is None else config
    settings = RuleSettings() if settings is None else settings
    if not isinstance(config, Config) or not isinstance(settings, RuleSettings):
        raise TypeError("rules require Config and RuleSettings")
    if memory is not None and not isinstance(memory, RuleMemory):
        raise TypeError("rules memory must be a RuleMemory or None")
    rejected = Decision(status=Status.REJECT_OUT_OF_DOMAIN)
    try:
        ego, ranges, valid, _ = validate_observation(observation, config)
        state = state_from_observation(observation)
        encode_state(state)
    except (TypeError, ValueError, KeyError, OverflowError):
        return rejected
    rejected = replace(
        rejected, sequence=state.sequence, timestamp_us=state.timestamp_us
    )
    if (
        config.tof_mount_height is None
        or settings.floor_band_m >= config.tof_mount_height
    ):
        return rejected
    maximum_age = settings.max_age_s
    if maximum_age is None:
        maximum_age = (config.latency_ticks + 1) * config.dt
    age = observation["tof_age_s"]
    if (
        observation["tof_sample_tick"] is None
        or age > maximum_age + 1e-12
        or max(state.ages_us[:3]) / 1_000_000 > maximum_age + 1e-12
    ):
        return replace(rejected, status=Status.REJECT_STALE_INPUT)
    rays = tof_directions(0, config)
    floor_band = _floor_band(rays, config, settings)
    heights = config.tof_mount_height + ranges * rays[..., 2]
    supported = valid & (ranges > 0) & (ranges < config.max_range)
    if (
        not supported.any(axis=0).all()
        or (supported & (heights < -floor_band)).any()
    ):
        return rejected
    obstacles = supported & (heights > floor_band)
    points_xy = ranges[..., None] * rays[..., :2]
    horizontal = ranges * np.linalg.norm(rays[..., :2], axis=-1)
    columns = np.min(np.where(obstacles, horizontal, config.max_range), axis=0)
    obstacle_points = points_xy[obstacles]
    if settings.register_motion:
        try:
            obstacle_points, columns = _registered_points(
                observation, config, rays, supported, obstacles
            )
        except (TypeError, ValueError, KeyError, OverflowError):
            return rejected
    blindspot_points, blindspot_ticks = _historical_blindspot_with_ticks(
        observation, config, rays, settings, floor_band
    )
    all_obstacle_points = (
        np.concatenate((obstacle_points, blindspot_points), axis=0)
        if blindspot_points.size
        else obstacle_points
    )
    sectors = [
        float(np.min(columns[indices]))
        for indices in ([0, 1, 2], [2, 3, 4, 5], [5, 6, 7])
    ]
    speed = min(float(ego[0]), config.max_speed)
    current_turn = float(
        np.clip(float(ego[1]), -config.max_turn_rate, config.max_turn_rate)
    )
    envelope = stopping_envelope(speed, age, config)
    if envelope >= config.max_range:
        return rejected
    ref_tick = (
        observation["tick"]
        if settings.register_motion
        else observation["tof_sample_tick"]
    )
    if memory is not None:
        _memory_prepare(memory, observation, ego, config, ref_tick)
        if memory.count:
            mem_points = np.column_stack(
                (memory.x[: memory.count], memory.y[: memory.count])
            )
            all_obstacle_points = (
                np.concatenate((all_obstacle_points, mem_points), axis=0)
                if all_obstacle_points.size
                else mem_points
            )
    reaction_s = age + config.dt
    noise_margin = 4.0 * config.noise_std
    clearance_radius = config.radius + noise_margin

    straight_poly = _sweep_polyline(speed, current_turn, 0.0, reaction_s, config)
    blocked = int(
        not _polyline_clear(all_obstacle_points, straight_poly, clearance_radius)
    )

    tier = 0
    if not blocked:
        for candidate in range(1, 4):
            momentum_speed = max(speed, config.max_speed * candidate / 3)
            if stopping_envelope(momentum_speed, age, config) >= config.max_range:
                break
            tier_poly = _sweep_polyline(
                momentum_speed, current_turn, 0.0, reaction_s, config
            )
            if _polyline_clear(all_obstacle_points, tier_poly, clearance_radius):
                tier = candidate

    goal_xy = np.array([float(ego[2]), float(ego[3])], dtype=np.float64)
    goal_dist = float(np.linalg.norm(goal_xy))
    bearing = math.atan2(goal_xy[1], goal_xy[0])

    lookahead_speed = max(speed, config.max_speed * 2 / 3)
    stop_dist = max(
        0.0, stopping_envelope(lookahead_speed, age, config) - config.radius
    )
    avoidance_radius = clearance_radius + 0.12
    goal_horizon = max(stop_dist, goal_dist)
    centre_lookahead = max(
        stop_dist, min(0.95, goal_horizon, config.max_range - avoidance_radius)
    )
    side_lookahead = max(
        stop_dist, min(0.85, goal_horizon, config.max_range - avoidance_radius)
    )
    centre_turn = (
        float(np.clip(2 * bearing, -config.max_turn_rate, config.max_turn_rate))
        if abs(bearing) <= config.field_of_view / 6
        else 0.0
    )
    maneuver_specs = (
        (config.max_turn_rate, side_lookahead),
        (centre_turn, centre_lookahead),
        (-config.max_turn_rate, side_lookahead),
    )
    maneuver_polys = [
        _sweep_polyline(
            lookahead_speed,
            current_turn,
            turn,
            reaction_s,
            config,
            lookahead_m=horizon,
            lookahead_turn_s=0.40,
        )
        for turn, horizon in maneuver_specs
    ]
    braking_polys = [
        _sweep_polyline(lookahead_speed, current_turn, turn, reaction_s, config)
        for turn, _ in maneuver_specs
    ]
    clear_candidates = [
        index
        for index in (1, 0, 2)
        if _polyline_clear(all_obstacle_points, braking_polys[index], clearance_radius)
        and _polyline_clear(
            all_obstacle_points, maneuver_polys[index], avoidance_radius
        )
        and (index != 1 or (not blocked and tier > 0))
    ]
    if not clear_candidates:
        clear_candidates = [
            index
            for index in (1, 0, 2)
            if _polyline_clear(
                all_obstacle_points, braking_polys[index], clearance_radius
            )
            and _polyline_clear(
                all_obstacle_points, maneuver_polys[index], clearance_radius
            )
            and (index != 1 or (not blocked and tier > 0))
        ]
    headings = (config.field_of_view / 3, 0.0, -config.field_of_view / 3)
    if clear_candidates:
        if (
            (blocked or tier == 0)
            and set(clear_candidates) == {0, 2}
            and abs(bearing) < 0.1
        ):
            sector = 0 if sectors[0] >= sectors[2] else 2
        else:
            sector = min(
                clear_candidates,
                key=lambda index: (
                    abs(bearing - headings[index]),
                    -sectors[index],
                ),
            )
    else:
        escape_sides = [
            index for index in (0, 2) if sectors[index] > clearance_radius
        ]
        sector = (
            max(escape_sides, key=lambda index: sectors[index])
            if escape_sides
            else 3
        )

    if not blocked and tier > 0 and sector in (0, 2):
        turn_choice = config.max_turn_rate if sector == 0 else -config.max_turn_rate
        safe_tier = 0
        for candidate in range(1, tier + 1):
            cand_speed = max(speed, config.max_speed * candidate / 3)
            turn_poly = _sweep_polyline(
                cand_speed, current_turn, turn_choice, reaction_s, config
            )
            if _polyline_clear(all_obstacle_points, turn_poly, clearance_radius):
                safe_tier = candidate
        tier = safe_tier

    if memory is not None:
        _memory_ingest(
            memory,
            observation["tick"],
            ref_tick,
            config,
            obstacle_points,
            blindspot_points,
            blindspot_ticks,
        )

    selections = (blocked, sector, tier)
    answers = tuple(
        Answer(
            question,
            tuple(float(index == selected) for index in range(len(options))),
            selected,
        )
        for (question, (_, options)), selected in zip(
            RULES_QUESTIONS.items(), selections, strict=True
        )
    )
    return replace(rejected, status=Status.OK, answers=answers)


def _map_synthetic_c1_normal_command(
    state_frame,
    decision_frame,
    *,
    reference_tick,
    config=None,
    settings=None,
    synthetic_test_only=False,
):
    """Map complete decoded fixture selections, never authorize their execution."""
    if synthetic_test_only is not True:
        raise ValueError("normal command fixture requires synthetic_test_only=True")
    work = {"state_decode_entries": 0, "decision_decode_entries": 0}
    result = {
        "schema": "micro-classifier/synthetic-c1-normal-command/1",
        "allowed_use": "conditional_decoded_normal_command_fixture_only",
        "status": "fallback",
        "reason": "unsupported_reference_tick",
        "fixture_command_mapped": False,
        "requested_command": {"target_speed_m_s": 0.0, "turn_rate_rad_s": 0.0},
        **{
            flag: False
            for flag in (
                "training_approved",
                "real_input_qualified",
                "free_space_qualified",
                "numerically_certified",
                "source_qualified",
                "native_execution_qualified",
                "command_admission_qualified",
            )
        },
        "work": work,
    }
    if type(reference_tick) is not int or not 0 <= reference_tick <= 85899:
        return result
    config = Config() if config is None else config
    settings = RuleSettings() if settings is None else settings
    if (
        type(config) is not Config
        or type(settings) is not RuleSettings
        or config.dt != 0.05
    ):
        result["reason"] = "unsupported_normal_mapping_profile"
        return result
    if any(
        type(frame) is not bytes or not 1 <= len(frame) <= 128
        for frame in (state_frame, decision_frame)
    ):
        result["reason"] = "unsupported_normal_frames"
        return result
    try:
        work["state_decode_entries"] = 1
        state = decode_state(state_frame)
        work["decision_decode_entries"] = 1
        decision = decode_decision(decision_frame)
    except (TypeError, ValueError):
        result["reason"] = "invalid_normal_frames"
        return result
    if state.sequence != reference_tick or state.timestamp_us != reference_tick * 50000:
        result["reason"] = "current_state_binding_mismatch"
        return result
    if (
        decision.sequence != state.sequence
        or decision.timestamp_us != state.timestamp_us
    ):
        result["reason"] = "normal_decision_binding_mismatch"
        return result
    if (
        decision.status != Status.OK
        or decision.catalogue_version != RULES_CATALOGUE_VERSION
        or decision.model_version != 0
    ):
        result["reason"] = "complete_active_ok_missing"
        return result
    if state.validity & 7 != 7:
        result["reason"] = "unsupported_host_groups"
        return result
    if state.task_id != 1 or state.faults != 0:
        result["reason"] = "unsupported_host_task_or_faults"
        return result
    maximum_age = settings.max_age_s
    if maximum_age is None:
        maximum_age = (config.latency_ticks + 1) * config.dt
    if max(state.ages_us[:3]) / 1_000_000 > maximum_age + 1e-12:
        result["reason"] = "stale_host_groups"
        return result
    if tuple(answer.question_id for answer in decision.answers) != tuple(
        RULES_QUESTIONS
    ):
        result["reason"] = "complete_active_ok_missing"
        return result
    blocked, sector, tier = (answer.selected for answer in decision.answers)
    if blocked or sector == 3 or tier == 0:
        result["reason"] = "normal_selection_requests_braking"
        return result
    result.update(
        status="mapped_conditional_normal_fixture",
        reason="complete_active_selections_mapped_without_goal_steering",
        fixture_command_mapped=True,
        requested_command={
            "target_speed_m_s": config.max_speed * tier / 3,
            "turn_rate_rad_s": (config.max_turn_rate, 0.0, -config.max_turn_rate)[
                sector
            ],
        },
        state_frame_hex=state_frame.hex(),
        decision_frame_hex=decision_frame.hex(),
        reference_tick=reference_tick,
    )
    return result


def host_action(state_frame, decision_frame, *, config=None, settings=None):
    """Diagnostic host controller; caller-declared absence/rejection commands braking."""
    config = Config() if config is None else config
    settings = RuleSettings() if settings is None else settings
    stopped = np.zeros(2)
    if decision_frame is None:
        return stopped
    try:
        state = decode_state(state_frame)
        decision = decode_decision(decision_frame)
    except (TypeError, ValueError):
        return stopped
    maximum_age = settings.max_age_s
    if maximum_age is None:
        maximum_age = (config.latency_ticks + 1) * config.dt
    if (
        decision.status != Status.OK
        or decision.catalogue_version != RULES_CATALOGUE_VERSION
        or decision.sequence != state.sequence
        or decision.timestamp_us != state.timestamp_us
        or state.validity & 7 != 7
        or max(state.ages_us[:3]) / 1_000_000 > maximum_age + 1e-12
    ):
        return stopped
    blocked, sector, tier = (answer.selected for answer in decision.answers)
    if sector == 3:
        return stopped
    bearing = math.atan2(state.goal_m[1], state.goal_m[0])
    goal_dist = math.hypot(*state.goal_m[:2])
    if sector == 0:
        turn = config.max_turn_rate
    elif sector == 2:
        turn = -config.max_turn_rate
    elif abs(bearing) <= config.field_of_view / 6:
        turn = float(np.clip(2 * bearing, -config.max_turn_rate, config.max_turn_rate))
    else:
        turn = 0.0
    if blocked or tier == 0:
        speed = 0.0
    else:
        tier_speed = config.max_speed * tier / 3
        if sector in (0, 2):
            tier_speed = min(tier_speed, config.max_speed * 2 / 3)
        speed = min(tier_speed, goal_dist)
    return np.array([speed, turn])


def wire_step(observation, *, config=None, settings=None, memory=None):
    """Loop back state and decision frames; no true pose, map or reference answers."""
    from interface.protocol import encode_decision

    state_frame = encode_state(state_from_observation(observation))
    state = decode_state(state_frame)
    module_input = dict(observation)
    module_input["ego"] = np.array(
        [state.velocity_m_s[0], state.angular_velocity_rad_s[2], *state.goal_m[:2]],
        dtype=np.float32,
    )
    module_input["goal_body_m"] = module_input["ego"][2:].copy()
    decision = decide(module_input, config=config, settings=settings, memory=memory)
    decision_frame = encode_decision(decision)
    return (
        host_action(state_frame, decision_frame, config=config, settings=settings),
        state_frame,
        decision_frame,
    )


def _diagnostic_episode(scene, seed, config, settings):
    from sim.navigation import evaluate_synthetic

    env = RoverEnv(config, make_scenario(scene, seed))
    observation, info = env.reset(seed=seed)
    comparisons = {
        name: {"matched": 0, "disagreed": 0, "unknown": 0}
        for name in ("path_blocked", "clear_sector", "speed_tier")
    }
    statuses = {status.name: 0 for status in Status}
    false_clear = 0
    total_reward = 0.0
    records = [
        {
            "kind": "metadata",
            "schema": "micro-classifier/rules-diagnostic/1",
            "allowed_use": "quarantined_heuristic_diagnostics_only",
            "training_approved": False,
            "task_labels": False,
            "seed": seed,
            "scenario": asdict(env.scenario),
            "config": asdict(config),
            "settings": asdict(settings),
            "policy": "observation_only_wire_rules",
        }
    ]
    while not env.done:
        action, state_frame, decision_frame = wire_step(
            observation, config=config, settings=settings
        )
        decision = decode_decision(decision_frame)
        statuses[Status(decision.status).name] += 1
        if decision.status == Status.OK:
            scenario = replace(
                env.scenario, start=(*env.position.tolist(), float(env.yaw))
            )
            reference = evaluate_synthetic(
                scenario,
                speed=env.speed,
                turn_rate=env.turn_rate,
                tof_age_s=observation["tof_age_s"],
                config=config,
                synthetic_test_only=True,
            )["answers"]
            for answer in decision.answers:
                name = next(
                    question.name.lower()
                    for question in RULES_QUESTIONS
                    if question == answer.question_id
                )
                predicted = RULES_QUESTIONS[answer.question_id][1][answer.selected]
                actual = reference[name]
                outcome = (
                    "unknown"
                    if actual is None
                    else "matched"
                    if actual == predicted
                    else "disagreed"
                )
                comparisons[name][outcome] += 1
                false_clear += int(
                    name == "path_blocked" and predicted == "false" and actual == "true"
                )
        following, reward, terminated, truncated, following_info = env.step(action)
        records.append(
            {
                "kind": "transition",
                "observation": observation,
                "state_frame_hex": state_frame.hex(),
                "decision_frame_hex": decision_frame.hex(),
                "action": action,
                "reward": reward,
                "terminated": terminated,
                "truncated": truncated,
                "diagnostic_info": info,
            }
        )
        total_reward += reward
        observation, info = following, following_info
    summary = {
        "kind": "summary",
        "scene": scene,
        "seed": seed,
        "ticks": env.tick,
        "total_reward": total_reward,
        "success": info["success"],
        "collision": info["collision"],
        "timeout": info["timeout"],
        "final_observation": observation,
        "diagnostic_info": info,
        "statuses": statuses,
        "reference_comparisons": comparisons,
        "heuristic_false_clear_vs_reference": false_clear,
    }
    records.append(summary)
    return records, summary


def run_diagnostics(output, report, *, seed=20261020, config=None, settings=None):
    """Eight bounded fresh diagnostic episodes, never a training/evaluation dataset."""
    config = Config() if config is None else config
    settings = RuleSettings() if settings is None else settings
    if not isinstance(config, Config) or not isinstance(settings, RuleSettings):
        raise TypeError("diagnostics require Config and RuleSettings")
    if type(seed) is not int or seed < 0 or config.max_ticks > 400:
        raise ValueError("diagnostics require a nonnegative seed and at most 400 ticks")
    output, report = Path(output).resolve(), Path(report).resolve()
    if (
        output.exists()
        or report.exists()
        or output == report
        or output in report.parents
        or report in output.parents
    ):
        raise ValueError("diagnostic outputs must be fresh and nonoverlapping")
    root = Path(__file__).resolve().parents[1]
    sources = {
        name: hashlib.sha256((root / name).read_bytes()).hexdigest()
        for name in (
            "sim/rules.py",
            "sim/rover.py",
            "sim/labels.py",
            "sim/navigation.py",
            "interface/protocol.py",
        )
    }
    output.mkdir(parents=True)
    report.parent.mkdir(parents=True, exist_ok=True)
    episodes = []
    for scene in ("clear", "obstacle", "corridor", "slalom"):
        for offset in range(2):
            records, summary = _diagnostic_episode(
                scene, seed + offset, config, settings
            )
            path = output / f"{scene}-{seed + offset}.jsonl"
            write_episode(path, records)
            episodes.append(
                {
                    **{
                        name: value
                        for name, value in summary.items()
                        if name not in ("kind", "final_observation", "diagnostic_info")
                    },
                    "path": str(path.relative_to(root))
                    if path.is_relative_to(root)
                    else str(path),
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    "state_frames": summary["ticks"],
                    "decision_frames": summary["ticks"],
                }
            )
    result = {
        "schema": "micro-classifier/rules-diagnostic-report/1",
        "allowed_use": "quarantined_heuristic_diagnostics_only",
        "training_approved": False,
        "task_labels": False,
        "calibrated": False,
        "physical_safety_claim": False,
        "rule_quality_qualified": False,
        "config": asdict(config),
        "settings": asdict(settings),
        "sources": sources,
        "episodes": episodes,
        "totals": {
            "episodes": len(episodes),
            **{
                name: sum(row[name] for row in episodes)
                for name in (
                    "ticks",
                    "success",
                    "collision",
                    "timeout",
                    "heuristic_false_clear_vs_reference",
                )
            },
        },
        "limitations": [
            "One-hot rule outputs are not calibrated probabilities or proof of clearance.",
            "Sparse point rays, Gaussian noise and heuristic floor removal remain unqualified.",
            "No motion compensation; age-bounded returns remain in the acquisition frame.",
            "Oracle comparisons use privileged current truth only after the controller chooses its action.",
            "Eight runs in four existing scene families are not independent task coverage or locked splits.",
            "Caller-declared missing decisions brake; no serial clock, real timeout or target execution was measured.",
            "Decision latency_us is an unmeasured diagnostic placeholder of zero, not measured execution time.",
        ],
    }
    with report.open("x") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write("\n")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=20261020)
    args = parser.parse_args()
    result = run_diagnostics(args.output, args.report, seed=args.seed)
    print(json.dumps(result["totals"], sort_keys=True))


if __name__ == "__main__":
    main()
