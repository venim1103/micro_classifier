"""Demo Task #1: deterministic rover oracle dataset, <32 KiB INT8 student training & dual export."""

from __future__ import annotations

import argparse
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import torch

from export.harness_export import export_student_bundle
from interface.protocol import (
    RULES_CATALOGUE_VERSION,
    Answer,
    Decision,
    State,
    Status,
    decode_state,
    encode_decision,
    encode_state,
)
from sim.rover import (
    Config,
    RoverEnv,
    make_scenario,
    state_from_observation,
    tof_directions,
)
from sim.rules import (
    _MEMORY_MAX_RANGE_M,
    RuleMemory,
    RuleSettings,
    _floor_band,
    _historical_blindspot_with_ticks,
    _memory_ingest,
    _memory_prepare,
    decide,
    host_action,
)
from sim.rules_stress import PROFILES_BY_NAME, SCENES, StressProfile
from train.specs import (
    ConvLayerSpec,
    HeadSpec,
    LinearLayerSpec,
    PoolLayerSpec,
    StudentSpec,
    TaskSpec,
)
from train.splits import make_split_manifest
from train.trainer import (
    DatasetSplit,
    LossConfig,
    TrainConfig,
    save_training_artifacts,
    train_student,
)

ROVER_TASK_NAME = "rover_demo_v1"
ROVER_MODEL_NAME = "rover_demo_v1"
ROVER_WEIGHT_BUDGET_BYTES = 32 * 1024
ROVER_DEMO_SCHEMA = "micro-classifier/rover-demo-run/1"

FEATURE_MODES: tuple[str, ...] = ("stateless", "history", "flank", "history_flank")
FEATURE_MODE_LAYOUTS: dict[str, tuple[tuple[int, int, int], int]] = {
    "stateless": ((2, 8, 8), 4),
    "history": ((4, 8, 8), 5),
    "flank": ((2, 8, 8), 13),
    "history_flank": ((4, 8, 8), 13),
}
INPUT_COUNT_TO_FEATURE_MODE: dict[int, str] = {
    shape[0] * shape[1] * shape[2] + aux_dim: mode
    for mode, (shape, aux_dim) in FEATURE_MODE_LAYOUTS.items()
}

DEFAULT_TRAIN_PROFILES: tuple[str, ...] = (
    "baseline",
    "noise_elevated",
    "dropout_elevated",
    "latency_elevated",
)
DEFAULT_TRAIN_SEEDS: tuple[int, ...] = (
    20261201,
    20261202,
    20261203,
    20261204,
    20261205,
    20261206,
)

_FLANK_FRONT_RAD = math.radians(55.0)
_FLANK_MID_RAD = math.radians(95.0)
_FLANK_REAR_RAD = math.radians(160.0)
_FLANK_HULL_MIN_X_M = -0.40


def _validate_feature_mode(feature_mode: str) -> str:
    if feature_mode not in FEATURE_MODE_LAYOUTS:
        raise ValueError(
            f"unsupported feature_mode {feature_mode!r}; expected one of {FEATURE_MODES}"
        )
    return feature_mode


def infer_feature_mode_from_input_count(input_count: int) -> str:
    """Resolve rover feature_mode deterministically from compiled model input_count."""
    mode = INPUT_COUNT_TO_FEATURE_MODE.get(int(input_count))
    if mode is None:
        raise ValueError(
            f"cannot infer rover feature_mode from input_count={input_count}; "
            f"known counts: {sorted(INPUT_COUNT_TO_FEATURE_MODE)}"
        )
    return mode


class RoverFlankTracker:
    """Pure sensor-geometry body-frame flank proximity tracker (never calls rules decide()).

    Maintains caller-owned odometry-integrated near-field obstacle points outside
    the +/-FOV/2 cone using the same 32-point fixed-capacity buffer as RuleMemory,
    and summarizes them into 8 bounded [0, 1] polar closeness bins.
    """

    def __init__(self) -> None:
        self.memory = RuleMemory()

    def reset(self) -> None:
        self.memory.reset()

    def update(
        self,
        observation: dict[str, Any],
        config: Config,
        settings: RuleSettings | None = None,
    ) -> np.ndarray:
        """Advance memory to current tick, return 8-float flank closeness, then ingest."""
        summary = np.zeros(8, dtype=np.float32)
        active_settings = RuleSettings() if settings is None else settings
        if (
            config.tof_mount_height is None
            or active_settings.floor_band_m >= config.tof_mount_height
        ):
            return summary

        ego = np.asarray(observation["ego"], dtype=np.float64).reshape(4)
        ranges = np.asarray(observation["tof_m"], dtype=np.float64).reshape(8, 8)
        valid = np.asarray(observation["tof_valid"], dtype=bool).reshape(8, 8)
        if not np.isfinite(ego).all():
            return summary

        rays = tof_directions(0, config)
        floor_band = _floor_band(rays, config, active_settings)
        heights = config.tof_mount_height + ranges * rays[..., 2]
        supported = valid & np.isfinite(ranges) & (ranges > 0.0) & (ranges < config.max_range)
        obstacles = supported & (heights > floor_band)
        points_xy = ranges[..., None] * rays[..., :2]
        obstacle_points = points_xy[obstacles]

        blindspot_points, blindspot_ticks = _historical_blindspot_with_ticks(
            observation, config, rays, active_settings, floor_band
        )

        tof_sample_tick = observation.get("tof_sample_tick")
        tick = int(observation["tick"])
        ref_tick = (
            tick
            if active_settings.register_motion or tof_sample_tick is None
            else int(tof_sample_tick)
        )
        _memory_prepare(self.memory, observation, ego, config, ref_tick)

        max_mem_range = min(float(config.max_range), float(_MEMORY_MAX_RANGE_M))
        if max_mem_range <= 0.0:
            return summary

        def _accumulate(px: float, py: float) -> None:
            dist = math.hypot(px, py)
            if not math.isfinite(dist) or dist >= max_mem_range:
                return
            brg = math.atan2(py, px)
            abs_brg = abs(brg)
            if abs_brg > _FLANK_REAR_RAD or py == 0.0:
                return
            side_offset = 0 if py > 0.0 else 4
            closeness = float(np.clip(1.0 - dist / max_mem_range, 0.0, 1.0))
            if abs_brg <= _FLANK_FRONT_RAD:
                b_idx = side_offset + 0
            elif abs_brg <= _FLANK_MID_RAD:
                b_idx = side_offset + 1
            else:
                b_idx = side_offset + 2
            summary[b_idx] = max(summary[b_idx], closeness)

            if px >= _FLANK_HULL_MIN_X_M:
                hull_closeness = float(
                    np.clip(1.0 - (dist - float(config.radius)) / 1.0, 0.0, 1.0)
                )
                h_idx = side_offset + 3
                summary[h_idx] = max(summary[h_idx], hull_closeness)

        for idx in range(self.memory.count):
            _accumulate(float(self.memory.x[idx]), float(self.memory.y[idx]))
        for pt in blindspot_points:
            _accumulate(float(pt[0]), float(pt[1]))

        _memory_ingest(
            self.memory,
            tick,
            ref_tick,
            config,
            obstacle_points,
            blindspot_points,
            blindspot_ticks,
        )
        return summary


@dataclass(frozen=True)
class RoverOracleDataset:
    """Deterministic synthetic oracle rollout dataset grouped by episode."""

    inputs: np.ndarray  # [N, input_count] float32
    hard_labels: dict[str, np.ndarray]  # head_name -> [N] int64
    sample_ids: tuple[str, ...]
    group_ids: tuple[str, ...]
    episode_count: int
    metadata: dict[str, Any]
    feature_mode: str = "stateless"


def rover_task_spec(*, feature_mode: str = "stateless") -> TaskSpec:
    """Return Demo Task #1 declarative TaskSpec for the requested feature_mode."""
    mode = _validate_feature_mode(feature_mode)
    input_shape, aux_dim = FEATURE_MODE_LAYOUTS[mode]
    task_name = ROVER_TASK_NAME if mode == "stateless" else f"{ROVER_TASK_NAME}_{mode}"
    return TaskSpec(
        name=task_name,
        input_shape=input_shape,
        aux_dim=aux_dim,
        catalogue_version=RULES_CATALOGUE_VERSION,
        heads=(
            HeadSpec(1, "path_blocked", "noul", ("false", "true")),
            HeadSpec(2, "clear_sector", "choice", ("left", "centre", "right", "none")),
            HeadSpec(3, "speed_tier", "score", ("0", "1", "2", "3")),
        ),
    )


def rover_student_spec(
    *, model_version: int = 1, feature_mode: str = "stateless"
) -> StudentSpec:
    """Return a compact (<16 KiB INT8) Conv2D+MLP student preserving 4 horizontal ToF sectors."""
    mode = _validate_feature_mode(feature_mode)
    linear_layers: tuple[LinearLayerSpec, ...]
    if mode == "stateless":
        linear_layers = (LinearLayerSpec(32, activation="relu", batch_norm=True),)
    else:
        linear_layers = (
            LinearLayerSpec(48, activation="relu", batch_norm=True),
            LinearLayerSpec(32, activation="relu", batch_norm=True),
        )
    return StudentSpec.conv2d_mlp(
        spatial_layers=(
            ConvLayerSpec(12, (3, 3), (1, 1), (1, 1), activation="relu", batch_norm=True),
            ConvLayerSpec(
                12, (3, 3), (2, 2), (1, 1), groups=12, activation="relu", batch_norm=True
            ),
            ConvLayerSpec(12, (1, 1), (1, 1), (0, 0), activation="relu", batch_norm=True),
            PoolLayerSpec(kernel_size=(4, 1), stride=(4, 1)),
        ),
        linear_layers=linear_layers,
        has_aux=True,
        dropout=0.0,
        model_version=model_version,
    )


def _oldest_valid_history_frame(
    observation: dict[str, Any],
    cur_norm: np.ndarray,
    cur_valid: np.ndarray,
    max_range: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Extract oldest valid historical ToF range/validity frame, falling back to current."""
    if not all(
        k in observation for k in ("history_tof_m", "history_tof_valid", "history_valid")
    ):
        return cur_norm, cur_valid
    h_valid = np.asarray(observation["history_valid"], dtype=bool)
    h_tof = np.asarray(observation["history_tof_m"], dtype=np.float32)
    h_tof_v = np.asarray(observation["history_tof_valid"], dtype=bool)
    if (
        h_valid.ndim != 1
        or len(h_valid) < 2
        or h_tof.shape != (len(h_valid), 8, 8)
        or h_tof_v.shape != (len(h_valid), 8, 8)
    ):
        return cur_norm, cur_valid
    prior_valid_slots = np.flatnonzero(h_valid[:-1])
    if len(prior_valid_slots) == 0:
        return cur_norm, cur_valid
    slot = int(prior_valid_slots[0])
    prev_ranges = h_tof[slot]
    prev_valid = h_tof_v[slot] & np.isfinite(prev_ranges)
    prev_norm = np.where(
        prev_valid, np.clip(prev_ranges / max_range, 0.0, 1.0), 0.0
    ).astype(np.float32)
    return prev_norm, prev_valid


def observation_to_features(
    observation: dict[str, Any],
    config: Config,
    *,
    settings: RuleSettings | None = None,
    feature_mode: str = "stateless",
    flank_tracker: RoverFlankTracker | None = None,
) -> np.ndarray:
    """Pack a validated rover observation into a deterministic float32 input vector.

    Layouts:
      - stateless (132):     (2, 8, 8) [cur_norm, cur_valid] + 4 aux [ego]
      - history (261):       (4, 8, 8) [cur_norm, cur_valid, prev_norm, delta] + 5 aux [ego, age]
      - flank (141):         (2, 8, 8) [cur_norm, cur_valid] + 13 aux [ego, age, 8 flank bins]
      - history_flank (269): (4, 8, 8) [cur_norm, cur_valid, prev_norm, delta] + 13 aux
    """
    mode = _validate_feature_mode(feature_mode)
    ranges = np.asarray(observation["tof_m"], dtype=np.float32).reshape(8, 8)
    valid = np.asarray(observation["tof_valid"], dtype=bool).reshape(8, 8)
    ego = np.asarray(observation["ego"], dtype=np.float32).reshape(4)
    if not np.isfinite(ego).all():
        raise ValueError("ego vector contains non-finite values")
    max_range = float(config.max_range)
    if max_range <= 0.0:
        raise ValueError("config.max_range must be positive")
    valid_finite = valid & np.isfinite(ranges)
    norm_ranges = np.where(
        valid_finite, np.clip(ranges / max_range, 0.0, 1.0), 0.0
    ).astype(np.float32)
    valid_mask = valid_finite.astype(np.float32)

    parts: list[np.ndarray] = [norm_ranges.ravel(), valid_mask.ravel()]
    if mode in ("history", "history_flank"):
        prev_norm, prev_valid = _oldest_valid_history_frame(
            observation, norm_ranges, valid_finite, max_range
        )
        both_valid = valid_finite & prev_valid
        delta = np.where(
            both_valid, np.clip(norm_ranges - prev_norm, -1.0, 1.0), 0.0
        ).astype(np.float32)
        parts.extend((prev_norm.ravel(), delta.ravel()))

    parts.append(ego)
    if mode != "stateless":
        tof_age = float(observation.get("tof_age_s", 0.0))
        age_norm = np.array([float(np.clip(tof_age / 0.5, 0.0, 1.0))], dtype=np.float32)
        parts.append(age_norm)
    if mode in ("flank", "history_flank"):
        if flank_tracker is not None:
            flank_vec = flank_tracker.update(observation, config, settings)
        else:
            flank_vec = RoverFlankTracker().update(observation, config, settings)
        parts.append(flank_vec)

    features = np.concatenate(parts).astype(np.float32)
    shape, aux_dim = FEATURE_MODE_LAYOUTS[mode]
    expected_len = shape[0] * shape[1] * shape[2] + aux_dim
    if features.shape != (expected_len,) or not np.isfinite(features).all():
        raise ValueError("constructed rover feature vector is invalid or non-finite")
    return np.ascontiguousarray(features)


def pre_inference_reject_status(
    observation: dict[str, Any],
    state: State,
    config: Config,
    settings: RuleSettings,
) -> Status | None:
    """Return fail-closed reject status for stale/out-of-domain frames before NN execution."""
    if config.tof_mount_height is None or settings.floor_band_m >= config.tof_mount_height:
        return Status.REJECT_OUT_OF_DOMAIN

    maximum_age = (
        settings.max_age_s
        if settings.max_age_s is not None
        else (config.latency_ticks + 1) * config.dt
    )
    tof_sample_tick = observation.get("tof_sample_tick")
    tof_age_s = float(observation.get("tof_age_s", float("inf")))
    if (
        tof_sample_tick is None
        or not np.isfinite(tof_age_s)
        or tof_age_s > maximum_age + 1e-12
        or max(state.ages_us[:3]) / 1_000_000.0 > maximum_age + 1e-12
    ):
        return Status.REJECT_STALE_INPUT

    try:
        ranges = np.asarray(observation["tof_m"], dtype=np.float32).reshape(8, 8)
        valid = np.asarray(observation["tof_valid"], dtype=bool).reshape(8, 8)
        ego = np.asarray(observation["ego"], dtype=np.float32).reshape(4)
    except (KeyError, TypeError, ValueError):
        return Status.REJECT_OUT_OF_DOMAIN

    if not np.isfinite(ego).all():
        return Status.REJECT_OUT_OF_DOMAIN
    if valid.any() and not np.isfinite(ranges[valid]).all():
        return Status.REJECT_OUT_OF_DOMAIN
    supported = valid & (ranges > 0.0) & (ranges < float(config.max_range))
    if not supported.any(axis=0).all():
        return Status.REJECT_OUT_OF_DOMAIN
    return None


def collect_rover_oracle_dataset(
    *,
    profiles: Sequence[StressProfile] | None = None,
    scenes: Sequence[str] = SCENES,
    seeds: Sequence[int] = DEFAULT_TRAIN_SEEDS,
    use_memory: bool = True,
    jitter_prob: float = 0.15,
    jitter_seed: int = 20261212,
    feature_mode: str = "stateless",
) -> RoverOracleDataset:
    """Collect deterministic synthetic oracle rollout samples labeled by sim/rules.py."""
    mode = _validate_feature_mode(feature_mode)
    active_profiles = (
        tuple(PROFILES_BY_NAME[name] for name in DEFAULT_TRAIN_PROFILES)
        if profiles is None
        else tuple(profiles)
    )
    if not active_profiles or not scenes or not seeds:
        raise ValueError("profiles, scenes, and seeds must be non-empty")

    rng = np.random.default_rng(jitter_seed)
    inputs_list: list[np.ndarray] = []
    blocked_list: list[int] = []
    sector_list: list[int] = []
    tier_list: list[int] = []
    sample_ids: list[str] = []
    group_ids: list[str] = []
    episode_count = 0

    for profile in active_profiles:
        config = profile.config
        settings = profile.settings
        for scene in scenes:
            for seed in seeds:
                episode_id = f"{profile.name}:{scene}:s{seed}"
                episode_count += 1
                env = RoverEnv(config, make_scenario(scene, seed=seed))
                observation, _ = env.reset(seed=seed)
                memory = RuleMemory() if use_memory else None
                flank_tracker = RoverFlankTracker() if mode in ("flank", "history_flank") else None
                tick = 0
                while not env.done:
                    state_frame = encode_state(state_from_observation(observation))
                    state = decode_state(state_frame)
                    module_input = dict(observation)
                    module_input["ego"] = np.array(
                        [
                            state.velocity_m_s[0],
                            state.angular_velocity_rad_s[2],
                            *state.goal_m[:2],
                        ],
                        dtype=np.float32,
                    )
                    module_input["goal_body_m"] = module_input["ego"][2:].copy()

                    oracle_dec = decide(
                        module_input, config=config, settings=settings, memory=memory
                    )
                    if (
                        oracle_dec.status == Status.OK
                        and pre_inference_reject_status(
                            module_input, state, config, settings
                        )
                        is None
                    ):
                        inputs_list.append(
                            observation_to_features(
                                module_input,
                                config,
                                settings=settings,
                                feature_mode=mode,
                                flank_tracker=flank_tracker,
                            )
                        )
                        blocked_list.append(oracle_dec.answers[0].selected)
                        sector_list.append(oracle_dec.answers[1].selected)
                        tier_list.append(oracle_dec.answers[2].selected)
                        sample_ids.append(f"{episode_id}:t{tick:04d}")
                        group_ids.append(episode_id)

                    action = host_action(
                        state_frame,
                        encode_decision(oracle_dec),
                        config=config,
                        settings=settings,
                    )
                    if jitter_prob > 0.0 and rng.random() < jitter_prob:
                        # Small deterministic steering perturbation exposes recovery states
                        # while keeping exact oracle supervision on every tick.
                        turn_jitter = float(rng.uniform(-0.35, 0.35))
                        action = np.array(
                            [
                                float(action[0]),
                                float(
                                    np.clip(
                                        action[1] + turn_jitter,
                                        -config.max_turn_rate,
                                        config.max_turn_rate,
                                    )
                                ),
                            ],
                            dtype=np.float64,
                        )
                    observation, _, _, _, _ = env.step(action)
                    tick += 1

    if len(inputs_list) < 12:
        raise ValueError("collected too few valid oracle samples for training")

    inputs_arr = np.ascontiguousarray(np.vstack(inputs_list), dtype=np.float32)
    hard_labels = {
        "path_blocked": np.asarray(blocked_list, dtype=np.int64),
        "clear_sector": np.asarray(sector_list, dtype=np.int64),
        "speed_tier": np.asarray(tier_list, dtype=np.int64),
    }
    return RoverOracleDataset(
        inputs=inputs_arr,
        hard_labels=hard_labels,
        sample_ids=tuple(sample_ids),
        group_ids=tuple(group_ids),
        episode_count=episode_count,
        metadata={
            "feature_mode": mode,
            "profiles": [p.name for p in active_profiles],
            "scenes": list(scenes),
            "seeds": list(seeds),
            "use_memory": bool(use_memory),
            "jitter_prob": float(jitter_prob),
            "sample_count": len(sample_ids),
            "episode_count": episode_count,
        },
        feature_mode=mode,
    )


def _parse_episode_group_id(group_id: str) -> tuple[StressProfile, str, int]:
    parts = group_id.split(":")
    if len(parts) != 3 or not parts[2].startswith("s"):
        raise ValueError(f"cannot parse rover episode group_id: {group_id!r}")
    profile_name, scene, seed_tok = parts
    if profile_name not in PROFILES_BY_NAME:
        raise ValueError(f"unknown StressProfile in group_id: {profile_name!r}")
    return PROFILES_BY_NAME[profile_name], scene, int(seed_tok[1:])


def _collect_train_only_dagger_split(
    model: torch.nn.Module,
    *,
    train_groups: Sequence[str],
    feature_mode: str,
    model_version: int,
    use_memory: bool = True,
) -> DatasetSplit:
    """Roll out current student strictly on train episode groups with oracle labeling."""
    mode = _validate_feature_mode(feature_mode)
    model.eval()
    inputs_list: list[np.ndarray] = []
    blocked_list: list[int] = []
    sector_list: list[int] = []
    tier_list: list[int] = []
    head_order = (
        (1, "path_blocked"),
        (2, "clear_sector"),
        (3, "speed_tier"),
    )

    with torch.inference_mode():
        for group_id in train_groups:
            profile, scene, seed = _parse_episode_group_id(group_id)
            config = profile.config
            settings = profile.settings
            env = RoverEnv(config, make_scenario(scene, seed=seed))
            observation, _ = env.reset(seed=seed)
            oracle_memory = RuleMemory() if use_memory else None
            flank_tracker = (
                RoverFlankTracker() if mode in ("flank", "history_flank") else None
            )

            while not env.done:
                state_frame = encode_state(state_from_observation(observation))
                state = decode_state(state_frame)
                module_input = dict(observation)
                module_input["ego"] = np.array(
                    [
                        state.velocity_m_s[0],
                        state.angular_velocity_rad_s[2],
                        *state.goal_m[:2],
                    ],
                    dtype=np.float32,
                )
                module_input["goal_body_m"] = module_input["ego"][2:].copy()

                oracle_dec = decide(
                    module_input, config=config, settings=settings, memory=oracle_memory
                )
                rej = pre_inference_reject_status(module_input, state, config, settings)
                if rej is not None:
                    student_dec = Decision(
                        sequence=state.sequence,
                        timestamp_us=state.timestamp_us,
                        status=rej,
                        model_version=model_version,
                        catalogue_version=RULES_CATALOGUE_VERSION,
                        answers=(),
                    )
                else:
                    feat = observation_to_features(
                        module_input,
                        config,
                        settings=settings,
                        feature_mode=mode,
                        flank_tracker=flank_tracker,
                    )
                    if oracle_dec.status == Status.OK:
                        inputs_list.append(feat)
                        blocked_list.append(oracle_dec.answers[0].selected)
                        sector_list.append(oracle_dec.answers[1].selected)
                        tier_list.append(oracle_dec.answers[2].selected)

                    probs = model.predict_probabilities(torch.from_numpy(feat[None, :]))
                    answers = []
                    for qid, hname in head_order:
                        p_vec = probs[hname][0].cpu().numpy().astype(np.float64)
                        answers.append(
                            Answer(
                                question_id=qid,
                                probabilities=tuple(float(v) for v in p_vec),
                                selected=int(np.argmax(p_vec)),
                            )
                        )
                    student_dec = Decision(
                        sequence=state.sequence,
                        timestamp_us=state.timestamp_us,
                        status=Status.OK,
                        model_version=model_version,
                        catalogue_version=RULES_CATALOGUE_VERSION,
                        answers=tuple(answers),
                    )

                action = host_action(
                    state_frame,
                    encode_decision(student_dec),
                    config=config,
                    settings=settings,
                )
                observation, _, _, _, _ = env.step(action)

    if not inputs_list:
        raise ValueError("DAgger rollout collected zero valid samples")
    return DatasetSplit(
        inputs=np.ascontiguousarray(np.vstack(inputs_list), dtype=np.float32),
        hard_labels={
            "path_blocked": np.asarray(blocked_list, dtype=np.int64),
            "clear_sector": np.asarray(sector_list, dtype=np.int64),
            "speed_tier": np.asarray(tier_list, dtype=np.int64),
        },
    )


def _concat_splits(a: DatasetSplit, b: DatasetSplit) -> DatasetSplit:
    return DatasetSplit(
        inputs=np.ascontiguousarray(np.vstack((a.inputs, b.inputs)), dtype=np.float32),
        hard_labels={
            k: np.concatenate((a.hard_labels[k], b.hard_labels[k]))
            for k in a.hard_labels
        },
    )


def _subset_split(dataset: RoverOracleDataset, indices: Sequence[int]) -> DatasetSplit:
    idx = np.asarray(indices, dtype=np.int64)
    return DatasetSplit(
        inputs=dataset.inputs[idx],
        hard_labels={k: v[idx] for k, v in dataset.hard_labels.items()},
    )


def select_calibration_inputs(
    train_inputs: np.ndarray, *, max_samples: int = 256
) -> np.ndarray:
    """Deterministically select evenly spaced calibration samples across all episodes."""
    n = train_inputs.shape[0]
    if n <= max_samples:
        return np.ascontiguousarray(train_inputs, dtype=np.float32)
    idx = np.linspace(0, n - 1, max_samples, dtype=np.int64)
    return np.ascontiguousarray(train_inputs[idx], dtype=np.float32)


def train_and_export_rover_demo(
    output_dir: str | Path,
    *,
    dataset: RoverOracleDataset | None = None,
    model_name: str = ROVER_MODEL_NAME,
    model_version: int = 1,
    feature_mode: str | None = None,
    dagger_rounds: int = 0,
    train_config: TrainConfig | None = None,
    split_seed: int = 20261212,
    eval_golden_count: int = 16,
) -> dict[str, Any]:
    """Train Demo Task #1 <32 KiB INT8 rover student and emit dual C11 + QDQ ONNX artifacts."""
    if type(dagger_rounds) is not int or dagger_rounds < 0:
        raise ValueError("dagger_rounds must be a non-negative integer")

    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    if dataset is None:
        mode = _validate_feature_mode("stateless" if feature_mode is None else feature_mode)
        dataset = collect_rover_oracle_dataset(feature_mode=mode)
    else:
        inferred = infer_feature_mode_from_input_count(dataset.inputs.shape[1])
        mode = inferred if feature_mode is None else _validate_feature_mode(feature_mode)
        if mode != inferred:
            raise ValueError(
                f"dataset input_count={dataset.inputs.shape[1]} implies {inferred!r}, "
                f"got feature_mode={mode!r}"
            )

    task_spec = rover_task_spec(feature_mode=mode)
    student_spec = rover_student_spec(model_version=model_version, feature_mode=mode)

    split_manifest = make_split_manifest(
        dataset.sample_ids,
        group_ids=dataset.group_ids,
        ratios=(0.7, 0.15, 0.15),
        seed=split_seed,
        task_name=task_spec.name,
    )
    train_indices = split_manifest["splits"]["train"]["indices"]
    val_indices = split_manifest["splits"]["val"]["indices"]
    test_indices = split_manifest["splits"]["test"]["indices"]

    train_split = _subset_split(dataset, train_indices)
    val_split = _subset_split(dataset, val_indices)
    test_split = _subset_split(dataset, test_indices)

    cfg = (
        TrainConfig(
            epochs=40,
            batch_size=64,
            lr=1e-2,
            weight_decay=1e-4,
            seed=split_seed,
            normalize_inputs=True,
            calibrate_temperatures=True,
            loss=LossConfig(
                brier_weight=0.1,
                head_weights={"path_blocked": 1.5, "clear_sector": 1.25, "speed_tier": 1.0},
            ),
        )
        if train_config is None
        else train_config
    )

    result = train_student(
        task_spec,
        student_spec,
        train_split,
        val_split,
        test_split,
        config=cfg,
        split_manifest=split_manifest,
    )

    dagger_samples_added = 0
    if dagger_rounds > 0:
        train_groups = tuple(split_manifest["splits"]["train"]["groups"])
        heldout_groups = set(split_manifest["splits"]["val"]["groups"]) | set(
            split_manifest["splits"]["test"]["groups"]
        )
        if set(train_groups) & heldout_groups:
            raise RuntimeError("split leakage detected between train and val/test groups")
        use_mem = bool(dataset.metadata.get("use_memory", True))
        agg_train = train_split
        for round_idx in range(dagger_rounds):
            extra = _collect_train_only_dagger_split(
                result.folded_model,
                train_groups=train_groups,
                feature_mode=mode,
                model_version=model_version,
                use_memory=use_mem,
            )
            dagger_samples_added += int(extra.inputs.shape[0])
            agg_train = _concat_splits(agg_train, extra)
            round_cfg = TrainConfig(
                epochs=cfg.epochs,
                batch_size=cfg.batch_size,
                lr=cfg.lr,
                weight_decay=cfg.weight_decay,
                seed=cfg.seed + round_idx + 1,
                normalize_inputs=cfg.normalize_inputs,
                calibrate_temperatures=cfg.calibrate_temperatures,
                calibration_min_temp=cfg.calibration_min_temp,
                calibration_max_temp=cfg.calibration_max_temp,
                loss=cfg.loss,
            )
            result = train_student(
                task_spec,
                student_spec,
                agg_train,
                val_split,
                test_split,
                config=round_cfg,
                split_manifest=split_manifest,
            )
        train_split = agg_train

    train_dir = out / "train"
    train_digests = save_training_artifacts(result, train_dir)

    cal_inputs = select_calibration_inputs(train_split.inputs, max_samples=256)
    np.save(train_dir / "calibration_inputs.npy", cal_inputs)
    eval_inputs = select_calibration_inputs(
        test_split.inputs, max_samples=eval_golden_count
    )

    export_dir = out / "export"
    export_manifest = export_student_bundle(
        train_dir / "checkpoint.pt",
        model_name,
        export_dir,
        calibration_inputs=cal_inputs,
        evaluation_inputs=eval_inputs,
    )

    weight_bytes = export_manifest["memory"]["weight_bytes"]
    if weight_bytes >= ROVER_WEIGHT_BUDGET_BYTES:
        raise ValueError(
            f"exported student weights ({weight_bytes} B) exceed "
            f"budget ({ROVER_WEIGHT_BUDGET_BYTES} B)"
        )

    summary = {
        "schema": ROVER_DEMO_SCHEMA,
        "model_name": model_name,
        "model_version": model_version,
        "feature_mode": mode,
        "dagger_rounds": dagger_rounds,
        "dagger_samples_added": dagger_samples_added,
        "catalogue_version": task_spec.catalogue_version,
        "dataset": dataset.metadata,
        "split_manifest_sha256": split_manifest["manifest_sha256"],
        "train_dir": str(train_dir),
        "export_dir": str(export_dir),
        "train_artifacts": train_digests,
        "train_metrics": result.metrics,
        "export_manifest": export_manifest,
        "qualification_flags": {
            "training_approved": False,
            "real_input_qualified": False,
            "safety_qualified": False,
            "command_admission_qualified": False,
        },
    }
    (out / "rover_demo_summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Train and dual-export Demo Task #1 (<32 KiB INT8) rover student."
    )
    parser.add_argument("--output", type=Path, required=True, help="Output directory")
    parser.add_argument(
        "--feature-mode",
        type=str,
        default="stateless",
        choices=FEATURE_MODES,
        help="Input feature representation",
    )
    parser.add_argument(
        "--dagger-rounds",
        type=int,
        default=0,
        help="Optional train-only DAgger aggregation rounds (0 disables)",
    )
    parser.add_argument("--epochs", type=int, default=40, help="Training epochs")
    parser.add_argument("--seed", type=int, default=20261212, help="Deterministic seed")
    args = parser.parse_args(argv)

    summary = train_and_export_rover_demo(
        args.output,
        feature_mode=args.feature_mode,
        dagger_rounds=args.dagger_rounds,
        train_config=TrainConfig(epochs=args.epochs, batch_size=64, lr=1e-2, seed=args.seed),
        split_seed=args.seed,
    )
    val_acc = summary["train_metrics"]["val_post_calibration"]["mean_accuracy"]
    test_acc = summary["train_metrics"]["test_post_calibration"]["mean_accuracy"]
    mem = summary["export_manifest"]["memory"]
    print(
        f"Demo Task #1 ({summary['feature_mode']}, dagger={summary['dagger_rounds']}) "
        f"exported to {args.output}: weights={mem['weight_bytes']} B, "
        f"arena={mem['required_arena_bytes']} B, val_acc={val_acc:.3f}, test_acc={test_acc:.3f}"
    )
    return 0


__all__ = [
    "DEFAULT_TRAIN_PROFILES",
    "DEFAULT_TRAIN_SEEDS",
    "FEATURE_MODES",
    "FEATURE_MODE_LAYOUTS",
    "INPUT_COUNT_TO_FEATURE_MODE",
    "ROVER_DEMO_SCHEMA",
    "ROVER_MODEL_NAME",
    "ROVER_TASK_NAME",
    "ROVER_WEIGHT_BUDGET_BYTES",
    "RoverFlankTracker",
    "RoverOracleDataset",
    "collect_rover_oracle_dataset",
    "infer_feature_mode_from_input_count",
    "observation_to_features",
    "pre_inference_reject_status",
    "rover_student_spec",
    "rover_task_spec",
    "select_calibration_inputs",
    "train_and_export_rover_demo",
]


if __name__ == "__main__":
    raise SystemExit(main())
