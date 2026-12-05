"""A deterministic NumPy planar rover simulator with circular obstacles.

Distances are meters; angles are radians; body axes are forward/left/up.
The 8x8 ToF grid uses synthetic point rays, not a VL53L8CX device model.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import time
from collections import deque
from copy import deepcopy
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path

import numpy as np


@dataclass(frozen=True)
class Config:
    dt: float = 0.05
    radius: float = 0.18
    max_speed: float = 0.6
    acceleration: float = 1.0
    max_turn_rate: float = 1.5
    field_of_view: float = math.pi / 4
    max_range: float = 4.0
    noise_std: float = 0.02
    dropout: float = 0.02
    latency_ticks: int = 2
    history_ticks: int = 8
    max_ticks: int = 400
    goal_tolerance: float = 0.25
    tick_cost: float = 0.01
    success_reward: float = 10.0
    collision_cost: float = 10.0
    tof_rate_hz: float | None = 15.0
    tof_mount_height: float | None = 0.15
    tof_mount_pitch: float = 0.0
    obstacle_height: float = 0.5
    wall_height: float = 1.0
    odometry_position_error: float = 0.0
    odometry_heading_error: float = 0.0
    odometry_latency_ticks: int = 0

    @classmethod
    def from_record(cls, record):
        """Preserve acquisition and planar geometry for older stored configs."""
        return cls(
            **{
                **record,
                "tof_rate_hz": record.get("tof_rate_hz"),
                "tof_mount_height": record.get("tof_mount_height"),
            }
        )

    def __post_init__(self):
        for name, value in asdict(self).items():
            if name in ("tof_rate_hz", "tof_mount_height") and value is None:
                continue
            try:
                finite = (
                    not isinstance(value, bool)
                    and isinstance(value, (int, float))
                    and math.isfinite(value)
                )
            except OverflowError:
                finite = False
            if not finite:
                raise ValueError(f"{name} must be finite")
        if self.tof_rate_hz is not None and not 0 < self.tof_rate_hz <= 15:
            raise ValueError(
                "8x8 ToF rate must be in (0, 15] Hz or None for legacy replay"
            )
        if self.tof_mount_height is not None and self.tof_mount_height <= 0:
            raise ValueError("ToF mounting height must be positive or None for replay")
        if abs(self.tof_mount_pitch) >= math.pi / 2:
            raise ValueError("ToF mounting pitch must be between -pi/2 and pi/2")
        if not 0 <= self.odometry_heading_error <= math.pi:
            raise ValueError("odometry heading error must be in [0, pi]")
        positive = (
            "dt",
            "radius",
            "max_speed",
            "acceleration",
            "max_turn_rate",
            "max_range",
            "goal_tolerance",
            "obstacle_height",
            "wall_height",
        )
        if any(getattr(self, name) <= 0 for name in positive):
            raise ValueError("time, geometry and motion limits must be positive")
        if not 0 < self.field_of_view < math.pi or not 0 <= self.dropout <= 1:
            raise ValueError("invalid sensor field of view or dropout probability")
        if (
            min(
                self.noise_std,
                self.tick_cost,
                self.success_reward,
                self.collision_cost,
                self.odometry_position_error,
            )
            < 0
        ):
            raise ValueError("noise and reward magnitudes must be nonnegative")
        for name in (
            "latency_ticks",
            "history_ticks",
            "max_ticks",
            "odometry_latency_ticks",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < (
                0 if name in ("latency_ticks", "odometry_latency_ticks") else 1
            ):
                raise ValueError(f"invalid {name}")


@dataclass(frozen=True)
class Scenario:
    name: str = "clear"
    bounds: tuple[float, float] = (6.0, 6.0)
    start: tuple[float, float, float] = (1.0, 3.0, 0.0)
    goal: tuple[float, float] = (5.0, 3.0)
    obstacles: tuple[tuple[float, float, float], ...] = ()
    obstacle_heights: tuple[float, ...] = ()

    def validate(self, config):
        if len(self.bounds) != 2 or len(self.start) != 3 or len(self.goal) != 2:
            raise ValueError("invalid scenario dimensions")
        values = [*self.bounds, *self.start, *self.goal]
        if self.obstacle_heights and (
            len(self.obstacle_heights) != len(self.obstacles)
            or any(
                isinstance(height, bool)
                or not isinstance(height, (int, float))
                or height <= 0
                for height in self.obstacle_heights
            )
        ):
            raise ValueError("obstacle heights must match obstacles and be positive")
        values.extend(self.obstacle_heights)
        for obstacle in self.obstacles:
            if len(obstacle) != 3 or obstacle[2] <= 0:
                raise ValueError("obstacles require x, y and a positive radius")
            values.extend(obstacle)
        if not np.isfinite(values).all() or min(self.bounds) <= 2 * config.radius:
            raise ValueError("invalid scenario geometry")
        for point in (self.start[:2], self.goal):
            if swept_collision(
                point, point, config.radius, self.obstacles, self.bounds
            ):
                raise ValueError("start or goal is not in free space")


class RoverEnv:
    """Trainer API: reset -> (observation, info); step -> obs, reward, done, timeout, info.

    Observations contain only ego-state, body-frame goal, delayed noisy ToF and
    history. World geometry and true pose are separated in info for diagnostics.
    Actions are desired forward speed in m/s and turn rate in rad/s.
    """

    def __init__(self, config=None, scenario=None):
        self.config = config or Config()
        self.scenario = scenario or Scenario()
        self.scenario.validate(self.config)
        self.reset()

    def reset(self, *, seed=0):
        self.rng = np.random.default_rng(seed)
        self.odometry_rng = np.random.default_rng(
            np.random.SeedSequence(seed).spawn(1)[0]
        )
        self.seed = seed
        self.tick = 0
        self.position = np.array(self.scenario.start[:2], dtype=np.float64)
        self.yaw = self.scenario.start[2]
        self.speed = self.turn_rate = 0.0
        self.done = False
        self._motion_receipt_source = None
        self._integration_source = None
        self._native_tof_source = None
        self._native_tof_timing_source = None
        self._native_tof_selection_source = None
        self._native_tof_wall_source = None
        self._native_tof_cylinder_source = None
        self._native_tof_direction_source = None
        self._native_tof_postprocessing_source = None
        self._native_goal_computation_source = None
        self.pending = deque()
        self.pending_ego = deque()
        self.ego_sample_tick = None
        self.history = deque(maxlen=self.config.history_ticks)
        self.sensor_tick = None
        self.sensor_phase = -1
        self.sensor_period_ticks = (
            None
            if self.config.tof_rate_hz is None
            else 1
            / (Fraction(str(self.config.dt)) * Fraction(str(self.config.tof_rate_hz)))
        )
        self.tof = np.zeros((8, 8), dtype=np.float32)
        self.valid = np.zeros((8, 8), dtype=bool)
        self._update_sensor()
        self._record_history()
        return self._observation(), self._info(False, False)

    def _update_sensor(
        self,
        *,
        native_source=None,
        capture_clock=False,
        selection_source=None,
        wall_source=None,
        cylinder_source=None,
        direction_source=None,
        postprocessing_source=None,
    ):
        """Quantize acquisitions to decision ticks; deliver pending frames every tick."""
        phase = (
            self.tick
            if self.sensor_period_ticks is None
            else self.tick // self.sensor_period_ticks
        )
        if phase != self.sensor_phase:
            if postprocessing_source is not None:
                options = {
                    "native_source": native_source,
                    "capture_clock": capture_clock,
                    "postprocessing_source": postprocessing_source,
                }
                for name, value in (
                    ("direction_source", direction_source),
                    ("selection_source", selection_source),
                    ("wall_source", wall_source),
                    ("cylinder_source", cylinder_source),
                ):
                    if value is not None:
                        options[name] = value
                self._sample(**options)
            elif direction_source is not None:
                options = {
                    "native_source": native_source,
                    "capture_clock": capture_clock,
                    "direction_source": direction_source,
                }
                for name, value in (
                    ("selection_source", selection_source),
                    ("wall_source", wall_source),
                    ("cylinder_source", cylinder_source),
                ):
                    if value is not None:
                        options[name] = value
                self._sample(**options)
            elif cylinder_source is not None:
                options = {
                    "native_source": native_source,
                    "capture_clock": capture_clock,
                    "cylinder_source": cylinder_source,
                }
                for name, value in (
                    ("selection_source", selection_source),
                    ("wall_source", wall_source),
                ):
                    if value is not None:
                        options[name] = value
                self._sample(**options)
            elif wall_source is not None:
                options = {
                    "native_source": native_source,
                    "capture_clock": capture_clock,
                    "wall_source": wall_source,
                }
                if selection_source is not None:
                    options["selection_source"] = selection_source
                self._sample(**options)
            elif selection_source is not None:
                self._sample(
                    native_source=native_source,
                    capture_clock=capture_clock,
                    selection_source=selection_source,
                )
            elif native_source is None:
                self._sample()
            else:
                self._sample(native_source=native_source, capture_clock=capture_clock)
            self.sensor_phase = phase
        while self.pending and self.pending[0][0] <= self.tick:
            _, self.sensor_tick, self.tof, self.valid = self.pending.popleft()

    def _sample(
        self,
        *,
        native_source=None,
        capture_clock=False,
        selection_source=None,
        wall_source=None,
        cylinder_source=None,
        direction_source=None,
        postprocessing_source=None,
    ):
        if postprocessing_source is not None:
            if type(postprocessing_source) is not dict or postprocessing_source:
                raise ValueError(
                    "native ToF postprocessing requires an empty builtin dictionary"
                )
            if native_source is None:
                raise ValueError(
                    "native ToF postprocessing requires native ToF source capture"
                )
            if any(
                postprocessing_source is companion
                for companion in (
                    native_source,
                    selection_source,
                    wall_source,
                    cylinder_source,
                    direction_source,
                )
            ):
                raise ValueError(
                    "native ToF postprocessing requires a separate source dictionary"
                )
            if type(self) is not RoverEnv:
                raise TypeError(
                    "native ToF postprocessing requires the actual RoverEnv"
                )
            _check_native_tof_source_inputs(
                self.position, self.yaw, self.scenario, self.config
            )
            _check_native_tof_postprocessing_inputs(self.config)
        if selection_source is not None and native_source is None:
            raise ValueError("native ToF selection requires native ToF source capture")
        if wall_source is not None and native_source is None:
            raise ValueError("native ToF wall requires native ToF source capture")
        if cylinder_source is not None and native_source is None:
            raise ValueError("native ToF cylinder requires native ToF source capture")
        if direction_source is not None and native_source is None:
            raise ValueError("native ToF direction requires native ToF source capture")
        config = self.config
        begin_ns = _motion_receipt_clock_ns() if capture_clock else None
        if direction_source is not None:
            options = {"source": native_source, "direction_source": direction_source}
            for name, value in (
                ("selection_source", selection_source),
                ("wall_source", wall_source),
                ("cylinder_source", cylinder_source),
            ):
                if value is not None:
                    options[name] = value
            grid = tof_ranges(self.position, self.yaw, self.scenario, config, **options)
        elif cylinder_source is not None:
            options = {"source": native_source, "cylinder_source": cylinder_source}
            for name, value in (
                ("selection_source", selection_source),
                ("wall_source", wall_source),
            ):
                if value is not None:
                    options[name] = value
            grid = tof_ranges(self.position, self.yaw, self.scenario, config, **options)
        elif wall_source is not None:
            options = {"source": native_source, "wall_source": wall_source}
            if selection_source is not None:
                options["selection_source"] = selection_source
            grid = tof_ranges(self.position, self.yaw, self.scenario, config, **options)
        elif selection_source is not None:
            grid = tof_ranges(
                self.position,
                self.yaw,
                self.scenario,
                config,
                source=native_source,
                selection_source=selection_source,
            )
        elif native_source is None:
            grid = tof_ranges(self.position, self.yaw, self.scenario, config)
        else:
            grid = tof_ranges(
                self.position, self.yaw, self.scenario, config, source=native_source
            )
        valid = (
            np.ones((8, 8), dtype=bool)
            if config.tof_mount_height is None
            else np.isfinite(grid) & (grid < config.max_range)
        )
        if postprocessing_source is None:
            grid += self.rng.normal(0, config.noise_std, grid.shape)
            valid &= self.rng.random((8, 8)) >= config.dropout
            grid = np.where(valid, np.clip(grid, 0, config.max_range), 0).astype(
                np.float32
            )
        else:
            pre_noise = grid.copy()
            valid_before = valid.copy()
            noise = self.rng.normal(0, config.noise_std, grid.shape)
            grid += noise
            noisy = grid.copy()
            dropout = self.rng.random((8, 8))
            valid &= dropout >= config.dropout
            clipped = np.clip(grid, 0, config.max_range)
            selected = np.where(valid, clipped, 0)
            grid = selected.astype(np.float32)
            postprocessing_source.update(
                schema="micro-classifier/native-tof-postprocessing-source/1",
                allowed_use="native_tof_postprocessing_diagnostics_only",
                status="recorded_native_tof_postprocessing_values",
                **{
                    flag: False
                    for flag in (
                        "fixture_permission_granted",
                        "training_approved",
                        "real_input_qualified",
                        "free_space_qualified",
                        "numerically_certified",
                        "source_qualified",
                        "native_execution_qualified",
                        "command_admission_qualified",
                    )
                },
                inputs={
                    "max_range_m": float(config.max_range),
                    "noise_std_m": float(config.noise_std),
                    "dropout": float(config.dropout),
                    "mount_height_m": None
                    if config.tof_mount_height is None
                    else float(config.tof_mount_height),
                },
                **{
                    name: values.copy()
                    for name, values in (
                        ("pre_noise_ranges_m", pre_noise),
                        ("valid_before_dropout", valid_before),
                        ("noise_draw_m", noise),
                        ("noisy_ranges_m", noisy),
                        ("dropout_draw", dropout),
                        ("valid_after_dropout", valid),
                        ("clipped_ranges_m", clipped),
                        ("selected_ranges_m", selected),
                        ("stored_ranges_m", grid),
                    )
                },
            )
        self.pending.append((self.tick + config.latency_ticks, self.tick, grid, valid))
        if native_source is not None:
            self._native_tof_source = {
                "rng": self.rng,
                "odometry_rng": self.odometry_rng,
                "tick": self.tick,
                "delivery_tick": self.tick + config.latency_ticks,
                "source": native_source,
                "tof_m": grid.copy(),
                "tof_valid": valid.copy(),
            }
        if selection_source is not None:
            self._native_tof_selection_source = {
                "schema": "micro-classifier/native-tof-selection-acquisition/1",
                "allowed_use": "native_tof_selection_diagnostics_only",
                "status": "recorded_native_tof_selection_acquisition",
                **{
                    flag: False
                    for flag in (
                        "fixture_permission_granted",
                        "training_approved",
                        "real_input_qualified",
                        "free_space_qualified",
                        "numerically_certified",
                        "source_qualified",
                        "native_execution_qualified",
                        "command_admission_qualified",
                    )
                },
                "rng": self.rng,
                "odometry_rng": self.odometry_rng,
                "tick": self.tick,
                "delivery_tick": self.tick + config.latency_ticks,
                "source": self._native_tof_source,
                "selection": selection_source,
            }
        if wall_source is not None:
            self._native_tof_wall_source = {
                "schema": "micro-classifier/native-tof-wall-acquisition/1",
                "allowed_use": "native_tof_wall_diagnostics_only",
                "status": "recorded_native_tof_wall_acquisition",
                **{
                    flag: False
                    for flag in (
                        "fixture_permission_granted",
                        "training_approved",
                        "real_input_qualified",
                        "free_space_qualified",
                        "numerically_certified",
                        "source_qualified",
                        "native_execution_qualified",
                        "command_admission_qualified",
                    )
                },
                "rng": self.rng,
                "odometry_rng": self.odometry_rng,
                "tick": self.tick,
                "delivery_tick": self.tick + config.latency_ticks,
                "source": self._native_tof_source,
                "wall": wall_source,
            }
        if cylinder_source is not None:
            self._native_tof_cylinder_source = {
                "schema": "micro-classifier/native-tof-cylinder-acquisition/1",
                "allowed_use": "native_tof_cylinder_diagnostics_only",
                "status": "recorded_native_tof_cylinder_acquisition",
                **{
                    flag: False
                    for flag in (
                        "fixture_permission_granted",
                        "training_approved",
                        "real_input_qualified",
                        "free_space_qualified",
                        "numerically_certified",
                        "source_qualified",
                        "native_execution_qualified",
                        "command_admission_qualified",
                    )
                },
                "rng": self.rng,
                "odometry_rng": self.odometry_rng,
                "tick": self.tick,
                "delivery_tick": self.tick + config.latency_ticks,
                "source": self._native_tof_source,
                "cylinder": cylinder_source,
            }
        if direction_source is not None:
            self._native_tof_direction_source = {
                "schema": "micro-classifier/native-tof-direction-acquisition/1",
                "allowed_use": "native_tof_direction_diagnostics_only",
                "status": "recorded_native_tof_direction_acquisition",
                **{
                    flag: False
                    for flag in (
                        "fixture_permission_granted",
                        "training_approved",
                        "real_input_qualified",
                        "free_space_qualified",
                        "numerically_certified",
                        "source_qualified",
                        "native_execution_qualified",
                        "command_admission_qualified",
                    )
                },
                "rng": self.rng,
                "odometry_rng": self.odometry_rng,
                "tick": self.tick,
                "delivery_tick": self.tick + config.latency_ticks,
                "source": self._native_tof_source,
                "direction": direction_source,
            }
        if postprocessing_source is not None:
            self._native_tof_postprocessing_source = {
                "schema": "micro-classifier/native-tof-postprocessing-acquisition/1",
                "allowed_use": "native_tof_postprocessing_diagnostics_only",
                "status": "recorded_native_tof_postprocessing_acquisition",
                **{
                    flag: False
                    for flag in (
                        "fixture_permission_granted",
                        "training_approved",
                        "real_input_qualified",
                        "free_space_qualified",
                        "numerically_certified",
                        "source_qualified",
                        "native_execution_qualified",
                        "command_admission_qualified",
                    )
                },
                "rng": self.rng,
                "odometry_rng": self.odometry_rng,
                "tick": self.tick,
                "delivery_tick": self.tick + config.latency_ticks,
                "source": self._native_tof_source,
                "postprocessing": postprocessing_source,
            }
        if capture_clock:
            end_ns = _motion_receipt_clock_ns()
            ordered = begin_ns is not None and end_ns is not None and end_ns >= begin_ns
            self._native_tof_timing_source = {
                "schema": "micro-classifier/native-tof-timing-source/1",
                "allowed_use": "native_tof_timing_diagnostics_only",
                "status": "recorded_native_tof_timing",
                "fixture_permission_granted": False,
                "training_approved": False,
                "real_input_qualified": False,
                "free_space_qualified": False,
                "numerically_certified": False,
                "source_qualified": False,
                "native_execution_qualified": False,
                "command_admission_qualified": False,
                "rng": self.rng,
                "odometry_rng": self.odometry_rng,
                "tick": self.tick,
                "delivery_tick": self.tick + config.latency_ticks,
                "source": self._native_tof_source,
                "clock": {
                    "domain": "python/time.monotonic_ns",
                    "scope": "tof_geometry_sampling_enqueue_and_source_copy",
                    "begin_ns": begin_ns,
                    "end_ns": end_ns,
                    "duration_ns": end_ns - begin_ns if ordered else None,
                    "status": "observed" if ordered else "unknown",
                    "qualified": False,
                },
            }

    def _record_history(self, *, goal_source=None):
        config = self.config
        world_goal = None
        if goal_source is not None:
            if type(goal_source) is not dict or goal_source:
                raise ValueError(
                    "native goal source requires an empty builtin dictionary"
                )
            world_goal = _check_native_goal_computation_inputs(self)
        position = self.position.copy()
        if config.odometry_position_error:
            angle = self.odometry_rng.uniform(-math.pi, math.pi)
            radius = config.odometry_position_error * math.sqrt(
                self.odometry_rng.random()
            )
            position += radius * np.array([math.cos(angle), math.sin(angle)])
        if world_goal is None:
            world_goal = np.asarray(self.scenario.goal)
        delta = world_goal - position
        cosine, sine = math.cos(self.yaw), math.sin(self.yaw)
        if config.odometry_heading_error:
            error = self.odometry_rng.uniform(
                -config.odometry_heading_error, config.odometry_heading_error
            )
            error_cosine, error_sine = math.cos(error), math.sin(error)
            cosine, sine = (
                cosine * error_cosine - sine * error_sine,
                sine * error_cosine + cosine * error_sine,
            )
        native_goal = (
            cosine * delta[0] + sine * delta[1],
            -sine * delta[0] + cosine * delta[1],
        )
        goal = np.array(native_goal, dtype=np.float32)
        self._native_goal_source = {
            "tick": self.tick,
            "position_m": tuple(map(float, position)),
            "yaw_rad": float(self.yaw),
            "goal_m": tuple(map(float, native_goal)),
        }
        if goal_source is not None:
            finite = (
                np.isfinite(delta).all()
                and math.isfinite(cosine)
                and math.isfinite(sine)
                and np.isfinite(native_goal).all()
                and np.isfinite(goal).all()
            )
            goal_source.update(
                schema="micro-classifier/native-goal-computation-source/1",
                allowed_use="native_goal_computation_diagnostics_only",
                status="recorded_native_goal_values"
                if finite
                else "unknown_nonfinite_native_goal_values",
                **{
                    flag: False
                    for flag in (
                        "fixture_permission_granted",
                        "training_approved",
                        "real_input_qualified",
                        "free_space_qualified",
                        "numerically_certified",
                        "source_qualified",
                        "native_execution_qualified",
                        "command_admission_qualified",
                    )
                },
                tick=self.tick,
                inputs={
                    "world_goal_m": world_goal.copy(),
                    "used_position_m": position.copy(),
                    "yaw_rad": float(self.yaw),
                    "odometry_position_error_m": config.odometry_position_error,
                    "odometry_heading_error_rad": config.odometry_heading_error,
                },
                values={
                    "delta_m": delta.copy(),
                    "used_cosine": cosine,
                    "used_sine": sine,
                    "native_goal_m": self._native_goal_source["goal_m"],
                    "stored_goal_m": goal.copy(),
                },
            )
        ego = np.array([self.speed, self.turn_rate, *goal], dtype=np.float32)
        self.pending_ego.append(
            (self.tick + config.odometry_latency_ticks, self.tick, ego)
        )
        if self.ego_sample_tick is None:
            self.ego_sample_tick, self.ego = self.tick, ego
        while self.pending_ego and self.pending_ego[0][0] <= self.tick:
            _, self.ego_sample_tick, self.ego = self.pending_ego.popleft()
        self.history.append((self.ego.copy(), self.tof.copy(), self.valid.copy()))

    def _observation(self):
        ego = self.history[-1][0].copy()
        goal = ego[2:].copy()
        count = self.config.history_ticks
        ego_history = np.zeros((count, 4), dtype=np.float32)
        tof_history = np.zeros((count, 8, 8), dtype=np.float32)
        valid_history = np.zeros((count, 8, 8), dtype=bool)
        history_valid = np.zeros(count, dtype=bool)
        for offset, (past_ego, past_tof, past_valid) in enumerate(
            self.history, start=count - len(self.history)
        ):
            ego_history[offset], tof_history[offset], valid_history[offset] = (
                past_ego,
                past_tof,
                past_valid,
            )
            history_valid[offset] = True
        age_ticks = (
            self.tick - self.sensor_tick
            if self.sensor_tick is not None
            else self.tick + 1
        )
        observation = {
            "schema": "micro-classifier/sim-observation/1",
            "tick": self.tick,
            "time_s": self.tick * self.config.dt,
            "ego": ego,
            "goal_body_m": goal,
            "tof_m": self.tof.copy(),
            "tof_valid": self.valid.copy(),
            "tof_age_s": age_ticks * self.config.dt,
            "tof_sample_tick": self.sensor_tick,
            "history_ego": ego_history,
            "history_tof_m": tof_history,
            "history_tof_valid": valid_history,
            "history_valid": history_valid,
        }
        if self.config.odometry_latency_ticks:
            observation["ego_sample_tick"] = self.ego_sample_tick
            observation["ego_age_s"] = (
                self.tick - self.ego_sample_tick
            ) * self.config.dt
        return observation

    def _info(self, collision, success):
        return {
            "ground_truth": {"position_m": self.position.copy(), "yaw_rad": self.yaw},
            "collision": collision,
            "success": success,
            "distance_to_goal_m": float(
                np.linalg.norm(np.asarray(self.scenario.goal) - self.position)
            ),
        }

    def step(
        self,
        action,
        *,
        capture_motion_receipt=False,
        capture_native_tof_source=False,
        capture_native_tof_timing=False,
        capture_native_tof_selection=False,
        capture_native_tof_wall=False,
        capture_native_tof_cylinder=False,
        capture_native_tof_direction=False,
        capture_native_tof_postprocessing=False,
        capture_native_goal_computation=False,
    ):
        if type(capture_motion_receipt) is not bool:
            raise ValueError("capture_motion_receipt must be a literal boolean")
        if type(capture_native_tof_source) is not bool:
            raise ValueError("capture_native_tof_source must be a literal boolean")
        if type(capture_native_tof_timing) is not bool:
            raise ValueError("capture_native_tof_timing must be a literal boolean")
        if type(capture_native_tof_selection) is not bool:
            raise ValueError("capture_native_tof_selection must be a literal boolean")
        if type(capture_native_tof_wall) is not bool:
            raise ValueError("capture_native_tof_wall must be a literal boolean")
        if type(capture_native_tof_cylinder) is not bool:
            raise ValueError("capture_native_tof_cylinder must be a literal boolean")
        if type(capture_native_tof_direction) is not bool:
            raise ValueError("capture_native_tof_direction must be a literal boolean")
        if type(capture_native_tof_postprocessing) is not bool:
            raise ValueError(
                "capture_native_tof_postprocessing must be a literal boolean"
            )
        if type(capture_native_goal_computation) is not bool:
            raise ValueError(
                "capture_native_goal_computation must be a literal boolean"
            )
        if capture_native_tof_timing and not capture_native_tof_source:
            raise ValueError("native ToF timing requires native ToF source capture")
        if capture_native_tof_selection and not capture_native_tof_source:
            raise ValueError("native ToF selection requires native ToF source capture")
        if capture_native_tof_wall and not capture_native_tof_source:
            raise ValueError("native ToF wall requires native ToF source capture")
        if capture_native_tof_cylinder and not capture_native_tof_source:
            raise ValueError("native ToF cylinder requires native ToF source capture")
        if capture_native_tof_direction and not capture_native_tof_source:
            raise ValueError("native ToF direction requires native ToF source capture")
        if capture_native_tof_postprocessing and not capture_native_tof_source:
            raise ValueError(
                "native ToF postprocessing requires native ToF source capture"
            )
        if capture_native_tof_postprocessing and type(self) is not RoverEnv:
            raise TypeError("native ToF postprocessing requires the actual RoverEnv")
        if self.done:
            raise RuntimeError("episode ended; call reset before step")
        if capture_native_goal_computation:
            _check_native_goal_computation_inputs(self)
        action = np.asarray(action, dtype=np.float64)
        if action.shape != (2,) or not np.isfinite(action).all():
            raise ValueError("action must contain finite speed and turn rate")
        config = self.config
        if capture_native_tof_source:
            _check_native_tof_source_inputs(
                self.position, self.yaw, self.scenario, config
            )
        if capture_native_tof_postprocessing:
            _check_native_tof_postprocessing_inputs(config)
        if capture_native_tof_selection and config.tof_mount_height is None:
            raise ValueError("native ToF selection requires mounted rays")
        if capture_native_tof_wall and config.tof_mount_height is None:
            raise ValueError("native ToF wall requires mounted rays")
        if capture_native_tof_cylinder and config.tof_mount_height is None:
            raise ValueError("native ToF cylinder requires mounted rays")
        if capture_native_tof_direction and config.tof_mount_height is None:
            raise ValueError("native ToF direction requires mounted rays")
        receipt = None
        integration_sources = None
        begin_ns = None
        if capture_motion_receipt:
            sweep_angle = (
                abs(
                    float(
                        np.clip(action[1], -config.max_turn_rate, config.max_turn_rate)
                    )
                )
                * config.dt
            )
            if not math.isfinite(sweep_angle) or sweep_angle > 128 * 0.1:
                raise ValueError("motion receipt segment budget exhausted")
            receipt = {
                "schema": "micro-classifier/simulator-motion-receipt/1",
                "allowed_use": "simulation_motion_diagnostics_only",
                "status": "recorded_simulator_motion",
                "fixture_permission_granted": False,
                "training_approved": False,
                "real_input_qualified": False,
                "free_space_qualified": False,
                "numerically_certified": False,
                "source_qualified": False,
                "native_execution_qualified": False,
                "command_admission_qualified": False,
                "tick_before": self.tick,
                "nominal_duration_s": config.dt,
                "config": asdict(config),
                "submitted_action": tuple(float(value) for value in action),
                "initial_action": (self.speed, self.turn_rate),
                "initial_pose_m_rad": (*map(float, self.position), float(self.yaw)),
                "segment_limit": 128,
                "segments": [],
            }
            integration_sources = []
            begin_ns = _motion_receipt_clock_ns()
        self._motion_receipt_source = None
        self._integration_source = None
        self._native_tof_source = None
        self._native_tof_timing_source = None
        self._native_tof_selection_source = None
        self._native_tof_wall_source = None
        self._native_tof_cylinder_source = None
        self._native_tof_direction_source = None
        self._native_tof_postprocessing_source = None
        self._native_goal_computation_source = None
        old_distance = float(
            np.linalg.norm(np.asarray(self.scenario.goal) - self.position)
        )
        target = float(np.clip(action[0], 0, config.max_speed))
        self.speed += float(
            np.clip(
                target - self.speed,
                -config.acceleration * config.dt,
                config.acceleration * config.dt,
            )
        )
        self.turn_rate = float(
            np.clip(action[1], -config.max_turn_rate, config.max_turn_rate)
        )
        segments = max(1, math.ceil(abs(self.turn_rate) * config.dt / 0.1))
        seconds = config.dt / segments
        collision = False
        if receipt is not None:
            receipt.update(
                clipped_target_speed_m_s=target,
                updated_speed_m_s=self.speed,
                clipped_turn_rate_rad_s=self.turn_rate,
                planned_segments=segments,
                interval_seconds=seconds,
            )
        for _ in range(segments):
            if integration_sources is None:
                position, yaw = integrate(
                    self.position, self.yaw, self.speed, self.turn_rate, seconds
                )
            else:
                integration_source = {}
                position, yaw = integrate(
                    self.position,
                    self.yaw,
                    self.speed,
                    self.turn_rate,
                    seconds,
                    source=integration_source,
                )
                integration_sources.append(integration_source)
            sagitta = (
                abs(self.speed / self.turn_rate)
                * (1 - math.cos(self.turn_rate * seconds / 2))
                if self.turn_rate
                else 0
            )
            rejected = swept_collision(
                self.position,
                position,
                config.radius + sagitta,
                self.scenario.obstacles,
                self.scenario.bounds,
            )
            if receipt is not None:
                receipt["segments"].append(
                    {
                        "index": len(receipt["segments"]),
                        "start_pose_m_rad": (
                            *map(float, self.position),
                            float(self.yaw),
                        ),
                        "candidate_end_pose_m_rad": (*map(float, position), float(yaw)),
                        "swept_radius_m": config.radius + sagitta,
                        "committed": not rejected,
                    }
                )
            if rejected:
                collision = True
                self.speed = self.turn_rate = 0.0
                break
            self.position, self.yaw = position, yaw
        self.tick += 1
        if capture_native_tof_postprocessing:
            options = {
                "native_source": {},
                "capture_clock": capture_native_tof_timing,
                "postprocessing_source": {},
            }
            for name, enabled in (
                ("direction_source", capture_native_tof_direction),
                ("wall_source", capture_native_tof_wall),
                ("cylinder_source", capture_native_tof_cylinder),
                ("selection_source", capture_native_tof_selection),
            ):
                if enabled:
                    options[name] = {}
            self._update_sensor(**options)
        elif capture_native_tof_direction:
            options = {
                "native_source": {},
                "capture_clock": capture_native_tof_timing,
                "direction_source": {},
            }
            for name, enabled in (
                ("wall_source", capture_native_tof_wall),
                ("cylinder_source", capture_native_tof_cylinder),
                ("selection_source", capture_native_tof_selection),
            ):
                if enabled:
                    options[name] = {}
            self._update_sensor(**options)
        elif capture_native_tof_cylinder:
            options = {
                "native_source": {},
                "capture_clock": capture_native_tof_timing,
                "cylinder_source": {},
            }
            if capture_native_tof_wall:
                options["wall_source"] = {}
            if capture_native_tof_selection:
                options["selection_source"] = {}
            self._update_sensor(**options)
        elif capture_native_tof_wall:
            options = {
                "native_source": {},
                "capture_clock": capture_native_tof_timing,
                "wall_source": {},
            }
            if capture_native_tof_selection:
                options["selection_source"] = {}
            self._update_sensor(**options)
        elif capture_native_tof_selection:
            self._update_sensor(
                native_source={},
                capture_clock=capture_native_tof_timing,
                selection_source={},
            )
        elif capture_native_tof_source:
            self._update_sensor(
                native_source={}, capture_clock=capture_native_tof_timing
            )
        else:
            self._update_sensor()
        if capture_native_goal_computation:
            goal_computation = {}
            self._record_history(goal_source=goal_computation)
            self._native_goal_computation_source = {
                "schema": "micro-classifier/native-goal-computation-acquisition/1",
                "rng": self.rng,
                "odometry_rng": self.odometry_rng,
                "tick": self.tick,
                "delivery_tick": self.tick + config.odometry_latency_ticks,
                "source": self._native_goal_source,
                "computation": goal_computation,
                "config": asdict(config),
                "scenario": self.scenario,
                "pose_m_rad": (*map(float, self.position), float(self.yaw)),
            }
        else:
            self._record_history()
        info = self._info(collision, False)
        success = not collision and info["distance_to_goal_m"] <= config.goal_tolerance
        info["success"] = success
        terminated = collision or success
        truncated = self.tick >= config.max_ticks and not terminated
        self.done = terminated or truncated
        info["timeout"] = truncated
        info["applied_action"] = np.array([self.speed, self.turn_rate])
        reward = old_distance - info["distance_to_goal_m"] - config.tick_cost
        reward += config.success_reward * success - config.collision_cost * collision
        observation = self._observation()
        if receipt is not None:
            end_ns = _motion_receipt_clock_ns()
            ordered = begin_ns is not None and end_ns is not None and end_ns >= begin_ns
            receipt.update(
                tick_after=self.tick,
                final_pose_m_rad=(*map(float, self.position), float(self.yaw)),
                final_action=(self.speed, self.turn_rate),
                complete_integration=not collision,
                committed_segments=len(receipt["segments"]) - int(collision),
                clock={
                    "domain": "python/time.monotonic_ns",
                    "scope": "state_transition_and_observation",
                    "begin_ns": begin_ns,
                    "end_ns": end_ns,
                    "duration_ns": end_ns - begin_ns if ordered else None,
                    "status": "observed" if ordered else "unknown",
                    "qualified": False,
                },
            )
            self._motion_receipt_source = {
                "rng": self.rng,
                "odometry_rng": self.odometry_rng,
                "receipt": deepcopy(receipt),
            }
            self._integration_source = {
                "rng": self.rng,
                "odometry_rng": self.odometry_rng,
                "tick_before": receipt["tick_before"],
                "tick_after": self.tick,
                "segments": integration_sources,
            }
            info["motion_receipt"] = receipt
        return observation, float(reward), terminated, truncated, info


def _check_native_goal_computation_inputs(environment):
    config = environment.config
    if (
        type(environment) is not RoverEnv
        or type(config) is not Config
        or type(environment.scenario) is not Scenario
    ):
        raise ValueError("native goal source owner or profile unsupported")
    config.__post_init__()
    if (
        type(environment.position) is not np.ndarray
        or environment.position.shape != (2,)
        or environment.position.dtype != np.dtype(np.float64)
        or not np.isfinite(environment.position).all()
        or type(environment.scenario.goal) is not tuple
        or len(environment.scenario.goal) != 2
    ):
        raise ValueError("native goal source position or goal unsupported")
    scalars = (environment.yaw, *environment.scenario.goal)
    if any(type(value) not in (int, float, np.float64) for value in scalars):
        raise ValueError("native goal source scalar inputs unsupported")
    try:
        finite = all(math.isfinite(value) for value in scalars)
    except OverflowError as error:
        raise ValueError("native goal source scalar inputs unsupported") from error
    if not finite:
        raise ValueError("native goal source scalar inputs unsupported")
    world_goal = np.asarray(environment.scenario.goal)
    if world_goal.dtype.kind not in "iuf":
        raise ValueError("native goal source goal word dtype unsupported")
    return world_goal


def _motion_receipt_clock_ns():
    """Read a diagnostic counter without claiming its reference or accuracy."""
    try:
        value = time.monotonic_ns()
    except OSError:
        return None
    return value if type(value) is int else None


def ray_ranges(position, angles, obstacles, bounds, maximum):
    """First circle or arena-wall intersection for each world-frame ray."""
    position = np.asarray(position, dtype=np.float64)
    directions = np.stack((np.cos(angles), np.sin(angles)), axis=-1)
    ranges = np.full(len(directions), maximum, dtype=np.float64)
    for axis in range(2):
        for wall in (0.0, bounds[axis]):
            distance = np.divide(
                wall - position[axis],
                directions[:, axis],
                out=np.full(len(directions), np.inf),
                where=np.abs(directions[:, axis]) > 1e-12,
            )
            ranges = np.minimum(ranges, np.where(distance >= 0, distance, np.inf))
    for centre_x, centre_y, radius in obstacles:
        offset = position - np.array([centre_x, centre_y])
        projection = directions @ offset
        discriminant = projection**2 - (offset @ offset - radius**2)
        root = np.sqrt(np.maximum(discriminant, 0))
        near, far = -projection - root, -projection + root
        distance = np.where(near >= 0, near, far)
        ranges = np.minimum(
            ranges, np.where((discriminant >= 0) & (distance >= 0), distance, np.inf)
        )
    return ranges


def tof_directions(yaw, config, *, source=None):
    """World-frame unit rays, upper-to-lower rows and left-to-right columns."""
    if source is not None:
        if type(source) is not dict or source:
            raise ValueError(
                "ToF direction source requires an empty builtin dictionary"
            )
        if type(config) is not Config:
            raise TypeError("ToF direction source requires the actual Config")
        if not all(
            math.isfinite(value)
            for value in (
                yaw,
                config.field_of_view,
                config.tof_mount_pitch,
                0 if config.tof_mount_height is None else config.tof_mount_height,
            )
        ):
            raise ValueError("ToF direction source requires finite native inputs")
    angles = np.linspace(config.field_of_view / 2, -config.field_of_view / 2, 8)
    elevation, azimuth = np.meshgrid(angles, angles, indexing="ij")
    if config.tof_mount_height is None:
        elevation = np.zeros((8, 8))
    elevation_cosine_forward = np.cos(elevation)
    azimuth_cosine = np.cos(azimuth)
    forward = elevation_cosine_forward * azimuth_cosine
    elevation_cosine_left = np.cos(elevation)
    azimuth_sine = np.sin(azimuth)
    left = elevation_cosine_left * azimuth_sine
    up = np.sin(elevation)
    sensor_forward, sensor_left, sensor_up = forward, left, up
    pitch = 0 if config.tof_mount_height is None else config.tof_mount_pitch
    cosine, sine = math.cos(pitch), math.sin(pitch)
    pitch_cosine, pitch_sine = cosine, sine
    forward, up = cosine * forward + sine * up, -sine * forward + cosine * up
    pitched_forward, pitched_up = forward, up
    cosine, sine = math.cos(yaw), math.sin(yaw)
    rays = np.stack(
        (cosine * forward - sine * left, sine * forward + cosine * left, up), axis=-1
    )
    if source is not None:
        source.update(
            schema="micro-classifier/native-tof-direction-source/1",
            allowed_use="native_tof_direction_diagnostics_only",
            status="recorded_native_tof_direction_values",
            **{
                flag: False
                for flag in (
                    "fixture_permission_granted",
                    "training_approved",
                    "real_input_qualified",
                    "free_space_qualified",
                    "numerically_certified",
                    "source_qualified",
                    "native_execution_qualified",
                    "command_admission_qualified",
                )
            },
            inputs={
                "yaw_rad": float(yaw),
                "field_of_view_rad": float(config.field_of_view),
                "mount_height_m": None
                if config.tof_mount_height is None
                else float(config.tof_mount_height),
                "mount_pitch_rad": float(config.tof_mount_pitch),
            },
            effective_pitch_rad=float(pitch),
            pitch_cosine=pitch_cosine,
            pitch_sine=pitch_sine,
            yaw_cosine=cosine,
            yaw_sine=sine,
            **{
                key: value.copy()
                for key, value in (
                    ("angles_rad", angles),
                    ("elevation_rad", elevation),
                    ("azimuth_rad", azimuth),
                    ("elevation_cosine_forward", elevation_cosine_forward),
                    ("azimuth_cosine", azimuth_cosine),
                    ("elevation_cosine_left", elevation_cosine_left),
                    ("azimuth_sine", azimuth_sine),
                    ("sensor_forward", sensor_forward),
                    ("sensor_left", sensor_left),
                    ("sensor_up", sensor_up),
                    ("pitched_forward", pitched_forward),
                    ("pitched_up", pitched_up),
                    ("world_frame_unit_rays", rays),
                )
            },
        )
    return rays


def _check_native_tof_source_inputs(position, yaw, scenario, config):
    if type(config) is not Config or type(scenario) is not Scenario:
        raise TypeError("ToF source requires the actual Config and Scenario")
    if len(scenario.obstacles) > 32:
        raise ValueError("ToF source obstacle budget exhausted")
    source_position = np.asarray(position)
    if (
        source_position.shape != (2,)
        or not np.isfinite(source_position).all()
        or not math.isfinite(yaw)
    ):
        raise ValueError("ToF source requires a finite native pose")


def _check_native_tof_postprocessing_inputs(config):
    if (
        not math.isfinite(config.noise_std)
        or config.noise_std < 0
        or not math.isfinite(config.dropout)
        or not 0 <= config.dropout <= 1
        or not math.isfinite(config.max_range)
        or config.max_range <= 0
    ):
        raise ValueError(
            "native ToF postprocessing requires supported finite sampling inputs"
        )


def _retain_native_tof_source(
    source, position, yaw, scenario, config, ranges, rays=None, floor=None
):
    source.update(
        schema="micro-classifier/native-tof-source/1",
        allowed_use="native_tof_diagnostics_only",
        status="recorded_native_tof_values",
        **{
            flag: False
            for flag in (
                "fixture_permission_granted",
                "training_approved",
                "real_input_qualified",
                "free_space_qualified",
                "numerically_certified",
                "source_qualified",
                "native_execution_qualified",
                "command_admission_qualified",
            )
        },
        inputs={
            "position_m": tuple(map(float, position)),
            "yaw_rad": float(yaw),
            "config": asdict(config),
            "scenario": asdict(scenario),
        },
        world_frame_unit_rays=None if rays is None else rays.copy(),
        floor_candidate_ranges_m=None if floor is None else floor.copy(),
        pre_noise_ranges_m=ranges.copy(),
    )


def tof_ranges(
    position,
    yaw,
    scenario,
    config,
    *,
    source=None,
    selection_source=None,
    wall_source=None,
    cylinder_source=None,
    direction_source=None,
):
    """Synthetic first returns from a floor, finite walls and capped cylinders."""
    if source is not None and (type(source) is not dict or source):
        raise ValueError("ToF source requires an empty builtin dictionary")
    if selection_source is not None:
        if type(selection_source) is not dict or selection_source:
            raise ValueError(
                "ToF selection source requires an empty builtin dictionary"
            )
        if selection_source is source:
            raise ValueError(
                "ToF native and selection sources require separate dictionaries"
            )
    if wall_source is not None:
        if type(wall_source) is not dict or wall_source:
            raise ValueError("ToF wall source requires an empty builtin dictionary")
        if wall_source is source or wall_source is selection_source:
            raise ValueError("ToF wall source requires a separate dictionary")
    if cylinder_source is not None:
        if type(cylinder_source) is not dict or cylinder_source:
            raise ValueError("ToF cylinder source requires an empty builtin dictionary")
        if any(
            cylinder_source is other
            for other in (source, selection_source, wall_source)
        ):
            raise ValueError("ToF cylinder source requires a separate dictionary")
    if direction_source is not None:
        if type(direction_source) is not dict or direction_source:
            raise ValueError(
                "ToF direction source requires an empty builtin dictionary"
            )
        if any(
            direction_source is other
            for other in (source, selection_source, wall_source, cylinder_source)
        ):
            raise ValueError("ToF direction source requires a separate dictionary")
    if any(
        value is not None
        for value in (
            source,
            selection_source,
            wall_source,
            cylinder_source,
            direction_source,
        )
    ):
        _check_native_tof_source_inputs(position, yaw, scenario, config)
    if selection_source is not None and config.tof_mount_height is None:
        raise ValueError("ToF selection source requires mounted rays")
    if wall_source is not None and config.tof_mount_height is None:
        raise ValueError("ToF wall source requires mounted rays")
    if cylinder_source is not None and config.tof_mount_height is None:
        raise ValueError("ToF cylinder source requires mounted rays")
    if direction_source is not None and config.tof_mount_height is None:
        raise ValueError("ToF direction source requires mounted rays")
    if config.tof_mount_height is None:
        angles = yaw + np.linspace(
            config.field_of_view / 2, -config.field_of_view / 2, 8
        )
        ranges = ray_ranges(
            position, angles, scenario.obstacles, scenario.bounds, config.max_range
        )
        ranges = np.broadcast_to(ranges, (8, 8)).copy()
        if source is not None:
            _retain_native_tof_source(source, position, yaw, scenario, config, ranges)
        return ranges
    direction_generation = {} if direction_source is not None else None
    rays = (
        tof_directions(yaw, config, source=direction_generation)
        if direction_source is not None
        else tof_directions(yaw, config)
    )
    directions, up = rays[..., :2], rays[..., 2]
    height = config.tof_mount_height
    ranges = np.divide(-height, up, out=np.full((8, 8), np.inf), where=up < 0)
    floor_source = (
        ranges.copy()
        if source is not None or wall_source is not None or direction_source is not None
        else None
    )
    wall_entries = [] if wall_source is not None else None
    if selection_source is not None:
        kinds = np.where(np.isfinite(ranges), 1, 0).astype(np.int8)
        indices = np.full((8, 8), -1, dtype=np.int8)
        tied = np.zeros((8, 8), dtype=bool)

        def remember(candidate, previous, kind, candidate_index):
            finite = np.isfinite(candidate)
            matching = finite & (ranges.view(np.uint64) == candidate.view(np.uint64))
            equal = finite & np.isfinite(previous) & (candidate == previous)
            tied[ranges < previous] = False
            tied[equal] = True
            kinds[matching] = kind
            indices[matching] = candidate_index

    for axis in range(2):
        for wall_index, wall in enumerate((0.0, scenario.bounds[axis])):
            wall_offset = wall - position[axis]
            distance = np.divide(
                wall_offset,
                directions[..., axis],
                out=np.full((8, 8), np.inf),
                where=directions[..., axis] != 0,
            )
            altitude = height + np.where(np.isfinite(distance), distance, 0) * up
            other_axis = 1 - axis
            across = (
                position[other_axis]
                + np.where(np.isfinite(distance), distance, 0)
                * directions[..., other_axis]
            )
            hit = (
                (distance >= 0)
                & (altitude >= 0)
                & (altitude <= config.wall_height)
                & (across >= 0)
                & (across <= scenario.bounds[other_axis])
            )
            candidate = np.where(hit, distance, np.inf)
            previous = ranges
            ranges = np.minimum(ranges, candidate)
            if selection_source is not None:
                remember(candidate, previous, 2, axis * 2 + wall_index)
            if wall_source is not None:
                wall_entries.append(
                    {
                        "wall_index": axis * 2 + wall_index,
                        "axis": axis,
                        "side": wall_index,
                        "wall_m": float(wall),
                        "position_axis_m": float(position[axis]),
                        "numerator_m": float(wall_offset),
                        "distance_m": distance.copy(),
                        "altitude_m": altitude.copy(),
                        "across_m": across.copy(),
                        "hit": hit.copy(),
                        "candidate_m": candidate.copy(),
                        "minimum_after_m": ranges.copy(),
                    }
                )
    cylinder_entries = [] if cylinder_source is not None else None
    wall_minimum = ranges.copy() if cylinder_source is not None else None
    horizontal_squared = np.sum(directions**2, axis=-1)
    for index, (centre_x, centre_y, radius) in enumerate(scenario.obstacles):
        top = (
            scenario.obstacle_heights[index]
            if scenario.obstacle_heights
            else config.obstacle_height
        )
        offset = np.asarray(position) - [centre_x, centre_y]
        projection = directions @ offset
        discriminant = projection**2 - horizontal_squared * (
            offset @ offset - radius**2
        )
        root = np.sqrt(np.maximum(discriminant, 0))
        if cylinder_source is not None:
            cylinder_entries.append(
                {
                    "obstacle_index": index,
                    "centre_m": (float(centre_x), float(centre_y)),
                    "radius_m": float(radius),
                    "top_m": float(top),
                    "offset_m": offset.copy(),
                    "projection_m": projection.copy(),
                    "discriminant_m2": discriminant.copy(),
                    "root_m": root.copy(),
                    "sides": [],
                }
            )
        for sign in (-1, 1):
            side_numerator = -projection + sign * root
            distance = np.divide(
                side_numerator,
                horizontal_squared,
                out=np.full((8, 8), np.inf),
                where=horizontal_squared > 0,
            )
            altitude = height + np.where(np.isfinite(distance), distance, 0) * up
            hit = (
                (discriminant >= 0)
                & (distance >= 0)
                & (altitude >= 0)
                & (altitude <= top)
            )
            candidate = np.where(hit, distance, np.inf)
            previous = ranges
            ranges = np.minimum(ranges, candidate)
            if selection_source is not None:
                remember(candidate, previous, 3 if sign == -1 else 4, index)
            if cylinder_source is not None:
                cylinder_entries[-1]["sides"].append(
                    {
                        "sign": sign,
                        "numerator_m": side_numerator.copy(),
                        "distance_m": distance.copy(),
                        "altitude_m": altitude.copy(),
                        "hit": hit.copy(),
                        "candidate_m": candidate.copy(),
                        "previous_minimum_m": previous.copy(),
                        "minimum_after_m": ranges.copy(),
                    }
                )
        top_offset = top - height
        distance = np.divide(top_offset, up, out=np.full((8, 8), np.inf), where=up != 0)
        relative = (
            offset
            + np.where(np.isfinite(distance), distance, 0)[..., None] * directions
        )
        distance_nonnegative = distance >= 0
        radial_squared = np.sum(relative**2, axis=-1)
        top_radius_squared = radius**2
        hit = distance_nonnegative & (radial_squared <= top_radius_squared)
        candidate = np.where(hit, distance, np.inf)
        previous = ranges
        ranges = np.minimum(ranges, candidate)
        if selection_source is not None:
            remember(candidate, previous, 5, index)
        if cylinder_source is not None:
            entry = cylinder_entries[-1]
            entry["sides"] = tuple(entry["sides"])
            entry["top"] = {
                "numerator_m": float(top_offset),
                "distance_m": distance.copy(),
                "relative_m": relative.copy(),
                "radial_squared_m2": radial_squared.copy(),
                "radius_squared_m2": float(top_radius_squared),
                "hit": hit.copy(),
                "candidate_m": candidate.copy(),
                "previous_minimum_m": previous.copy(),
                "minimum_after_m": ranges.copy(),
            }
    if source is not None:
        _retain_native_tof_source(
            source, position, yaw, scenario, config, ranges, rays, floor_source
        )
    if selection_source is not None:
        names = (
            "none",
            "floor",
            "wall",
            "cylinder_near",
            "cylinder_far",
            "cylinder_top",
        )
        selection_source.update(
            schema="micro-classifier/native-tof-selection-source/1",
            allowed_use="native_tof_selection_diagnostics_only",
            status="recorded_native_minimum_correspondence",
            **{
                flag: False
                for flag in (
                    "fixture_permission_granted",
                    "training_approved",
                    "real_input_qualified",
                    "free_space_qualified",
                    "numerically_certified",
                    "source_qualified",
                    "native_execution_qualified",
                    "command_admission_qualified",
                )
            },
            inputs={
                "position_m": tuple(map(float, position)),
                "yaw_rad": float(yaw),
                "config": asdict(config),
                "scenario": asdict(scenario),
            },
            candidate_count=5 + 3 * len(scenario.obstacles),
            last_matching_candidate_kind=tuple(names[int(kind)] for kind in kinds.flat),
            last_matching_candidate_index=tuple(map(int, indices.flat)),
            equal_minimum_observed=tuple(map(bool, tied.flat)),
            pre_noise_ranges_m=ranges.copy(),
        )
    if wall_source is not None:
        wall_source.update(
            schema="micro-classifier/native-tof-wall-source/1",
            allowed_use="native_tof_wall_diagnostics_only",
            status="recorded_native_wall_calculation_values",
            **{
                flag: False
                for flag in (
                    "fixture_permission_granted",
                    "training_approved",
                    "real_input_qualified",
                    "free_space_qualified",
                    "numerically_certified",
                    "source_qualified",
                    "native_execution_qualified",
                    "command_admission_qualified",
                )
            },
            inputs={
                "position_m": tuple(map(float, position)),
                "yaw_rad": float(yaw),
                "config": asdict(config),
                "scenario": asdict(scenario),
            },
            world_frame_unit_rays=rays.copy(),
            floor_candidate_ranges_m=floor_source.copy(),
            walls=tuple(wall_entries),
            pre_noise_ranges_m=ranges.copy(),
        )
    if cylinder_source is not None:
        cylinder_source.update(
            schema="micro-classifier/native-tof-cylinder-source/1",
            allowed_use="native_tof_cylinder_diagnostics_only",
            status="recorded_native_cylinder_calculation_values",
            **{
                flag: False
                for flag in (
                    "fixture_permission_granted",
                    "training_approved",
                    "real_input_qualified",
                    "free_space_qualified",
                    "numerically_certified",
                    "source_qualified",
                    "native_execution_qualified",
                    "command_admission_qualified",
                )
            },
            inputs={
                "position_m": tuple(map(float, position)),
                "yaw_rad": float(yaw),
                "config": asdict(config),
                "scenario": asdict(scenario),
            },
            world_frame_unit_rays=rays.copy(),
            horizontal_squared=horizontal_squared.copy(),
            post_wall_ranges_m=wall_minimum,
            cylinders=tuple(cylinder_entries),
            pre_noise_ranges_m=ranges.copy(),
        )
    if direction_source is not None:
        _retain_native_tof_source(
            direction_source,
            position,
            yaw,
            scenario,
            config,
            ranges,
            rays,
            floor_source,
        )
        direction_source.update(
            schema="micro-classifier/native-tof-direction-trace/1",
            allowed_use="native_tof_direction_diagnostics_only",
            status="recorded_native_tof_direction_and_range_values",
            direction_generation=direction_generation,
        )
    return ranges


def swept_collision(start, end, radius, obstacles, bounds):
    """Test the full segment, not just its endpoint, against inflated obstacles."""
    start, end = np.asarray(start), np.asarray(end)
    if np.any(np.minimum(start, end) <= radius) or np.any(
        np.maximum(start, end) >= np.asarray(bounds) - radius
    ):
        return True
    delta = end - start
    length_squared = float(delta @ delta)
    for centre_x, centre_y, obstacle_radius in obstacles:
        centre = np.array([centre_x, centre_y])
        fraction = (
            0
            if length_squared == 0
            else np.clip((centre - start) @ delta / length_squared, 0, 1)
        )
        closest = start + fraction * delta
        if np.linalg.norm(closest - centre) <= radius + obstacle_radius:
            return True
    return False


def integrate(position, yaw, speed, turn_rate, seconds, *, source=None):
    """Exact constant-twist unicycle motion over one integration interval."""
    if source is not None and (type(source) is not dict or source):
        raise ValueError("integration source requires an empty builtin dictionary")
    angle = turn_rate * seconds
    half_angle = angle / 2
    midpoint = yaw + half_angle
    speed_interval = speed * seconds
    sinc_divisor = 2 * math.pi
    sinc_argument = angle / sinc_divisor
    sinc_value = np.sinc(sinc_argument)
    distance = speed_interval * sinc_value
    initial_position = np.asarray(position)
    cosine, sine = math.cos(midpoint), math.sin(midpoint)
    displacement = distance * np.array([cosine, sine])
    next_position = initial_position + displacement
    heading_increment = yaw + angle
    heading_shift_offset = math.pi
    shifted_heading = heading_increment + heading_shift_offset
    period = 2 * math.pi
    wrapped_heading = shifted_heading % period
    heading_return_offset = math.pi
    next_yaw = wrapped_heading - heading_return_offset
    if source is not None:
        source.update(
            schema="micro-classifier/native-integration-source/1",
            allowed_use="native_integration_diagnostics_only",
            fixture_permission_granted=False,
            numerically_certified=False,
            native_execution_qualified=False,
            inputs={
                "position_m": tuple(map(float, initial_position)),
                "yaw_rad": float(yaw),
                "speed_m_s": float(speed),
                "turn_rate_rad_s": float(turn_rate),
                "seconds": float(seconds),
            },
            values={
                "angle_rad": float(angle),
                "half_angle_rad": float(half_angle),
                "midpoint_rad": float(midpoint),
                "speed_interval_m": float(speed_interval),
                "sinc_divisor_rad": float(sinc_divisor),
                "sinc_argument": float(sinc_argument),
                "sinc_value": float(sinc_value),
                "distance_m": float(distance),
                "cos_midpoint": float(cosine),
                "sin_midpoint": float(sine),
                "displacement_m": tuple(map(float, displacement)),
                "heading_increment_rad": float(heading_increment),
                "heading_shift_offset_rad": float(heading_shift_offset),
                "shifted_heading_rad": float(shifted_heading),
                "period_rad": float(period),
                "wrapped_heading_rad": float(wrapped_heading),
                "heading_return_offset_rad": float(heading_return_offset),
                "next_yaw_rad": float(next_yaw),
                "next_position_m": tuple(map(float, next_position)),
            },
        )
    return next_position, next_yaw


def make_scenario(name, seed=0):
    rng = np.random.default_rng(seed)
    if name == "clear":
        return Scenario()
    if name == "obstacle":
        return Scenario(
            name=name, obstacles=((3.0, 3.0 + rng.uniform(-0.15, 0.15), 0.35),)
        )
    if name == "corridor":
        obstacles = tuple(
            (float(column), row, 0.3)
            for column in np.arange(1.5, 5, 0.7)
            for row in (2.1, 3.9)
        )
        return Scenario(name=name, obstacles=obstacles)
    if name == "slalom":
        return Scenario(name=name, obstacles=((2.2, 3.25, 0.3), (3.6, 2.75, 0.3)))
    raise ValueError(f"unknown scenario: {name}")


class ReactivePolicy:
    """Illustrative sensor-only reactive policy, not an operational safety controller."""

    def __init__(self, config):
        self.config = config
        self.avoid_side = 0

    def __call__(self, observation):
        config = self.config
        valid = observation["tof_valid"]
        if (
            not valid.any()
            or observation["tof_age_s"] > (config.latency_ticks + 1) * config.dt
        ):
            return np.zeros(2)
        column_ranges = np.min(np.where(valid, observation["tof_m"], np.inf), axis=0)
        if not np.isfinite(column_ranges).all():
            return np.zeros(2)
        goal = observation["goal_body_m"]
        distance = float(np.linalg.norm(goal))
        bearing = math.atan2(goal[1], goal[0])
        speed = float(observation["ego"][0])
        margin = (
            config.radius
            + speed**2 / (2 * config.acceleration)
            + speed * observation["tof_age_s"]
            + 0.35
        )
        clearance = float(np.min(column_ranges[2:6]))
        if clearance < margin:
            if not self.avoid_side:
                self.avoid_side = (
                    1
                    if np.mean(column_ranges[:3]) >= np.mean(column_ranges[5:])
                    else -1
                )
            return np.array([0.0, self.avoid_side * config.max_turn_rate])
        if clearance > margin + 0.5:
            self.avoid_side = 0
        steering = float(
            np.clip(2 * bearing, -config.max_turn_rate, config.max_turn_rate)
        )
        if self.avoid_side:
            steering = self.avoid_side * config.max_turn_rate * 0.5
        desired_speed = min(config.max_speed, distance) * max(0.0, math.cos(bearing))
        if abs(bearing) > 0.7:
            desired_speed = 0.0
        return np.array([desired_speed, steering])


class ScriptedExpert:
    """Privileged map-aware reference using SciPy Dijkstra, not a deployed policy."""

    def __init__(self, env):
        from scipy.sparse import coo_array
        from scipy.sparse.csgraph import dijkstra

        self.env = env
        config, scenario = env.config, env.scenario
        spacing = 0.1
        margin = config.radius + 0.15
        horizontal = np.arange(margin, scenario.bounds[0] - margin, spacing)
        vertical = np.arange(margin, scenario.bounds[1] - margin, spacing)
        grid_x, grid_y = np.meshgrid(horizontal, vertical)
        points = np.stack((grid_x.ravel(), grid_y.ravel()), axis=1)
        self.path = None
        if not len(points):
            return
        free = np.ones(len(points), dtype=bool)
        for centre_x, centre_y, radius in scenario.obstacles:
            free &= (
                np.linalg.norm(points - [centre_x, centre_y], axis=1)
                > radius + margin + spacing / 2
            )
        identifiers = np.arange(len(points)).reshape(grid_x.shape)
        edges = [
            (identifiers[:, :-1].ravel(), identifiers[:, 1:].ravel()),
            (identifiers[:-1, :].ravel(), identifiers[1:, :].ravel()),
        ]
        left = np.concatenate([edge[0] for edge in edges])
        right = np.concatenate([edge[1] for edge in edges])
        keep = free[left] & free[right]
        left, right = left[keep], right[keep]
        graph = coo_array(
            (
                np.full(len(left) * 2, spacing),
                (np.concatenate((left, right)), np.concatenate((right, left))),
            ),
            shape=(len(points), len(points)),
        ).tocsr()
        start = int(
            np.argmin(
                np.where(free, np.linalg.norm(points - env.position, axis=1), np.inf)
            )
        )
        goal = int(
            np.argmin(
                np.where(free, np.linalg.norm(points - scenario.goal, axis=1), np.inf)
            )
        )
        distances, predecessors = dijkstra(
            graph, indices=start, return_predecessors=True
        )
        self.path = None
        if np.isfinite(distances[goal]) and free[start] and free[goal]:
            route = [goal]
            while route[-1] != start:
                route.append(int(predecessors[route[-1]]))
            self.path = [points[index] for index in reversed(route)] + [
                np.asarray(scenario.goal)
            ]

    def __call__(self, observation):
        env = self.env
        if not self.path or not observation["tof_valid"].any():
            return np.zeros(2)
        waypoint = None
        for candidate in reversed(self.path):
            if not swept_collision(
                env.position,
                candidate,
                env.config.radius + 0.1,
                env.scenario.obstacles,
                env.scenario.bounds,
            ):
                waypoint = candidate
                break
        if waypoint is None:
            return np.zeros(2)
        delta = waypoint - env.position
        error = (math.atan2(delta[1], delta[0]) - env.yaw + math.pi) % (
            2 * math.pi
        ) - math.pi
        steering = float(
            np.clip(3 * error, -env.config.max_turn_rate, env.config.max_turn_rate)
        )
        speed = min(
            env.config.max_speed,
            math.sqrt(2 * env.config.acceleration * float(np.linalg.norm(delta))),
        )
        if abs(error) > 0.3:
            speed = 0.0
        return np.array([speed, steering])


def json_value(value):
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    raise TypeError(f"not JSON serializable: {type(value).__name__}")


def rollout(env, policy=None):
    """Collect one deterministic episode; world truth stays separate from inputs."""
    observation, info = env.reset(seed=env.seed)
    policy = policy or ScriptedExpert(env)
    records = [
        {
            "schema": "micro-classifier/sim-episode/1",
            "kind": "metadata",
            "seed": env.seed,
            "scenario": asdict(env.scenario),
            "config": asdict(env.config),
            "policy": type(policy).__name__,
            "privileged_expert": isinstance(policy, ScriptedExpert),
            "limitations": [
                "Planar rays repeated vertically, not VL53L8CX emulation."
                if env.config.tof_mount_height is None
                else "Synthetic floor/cylinder point rays, not VL53L8CX emulation.",
                "Simulation-only physics and rewards, not measured hardware limits.",
                "No teacher labels, student or hardware safety validation.",
            ],
            "observation": observation,
            "info": info,
        }
    ]
    total_reward = 0.0
    while not env.done:
        action = np.asarray(policy(observation))
        following, reward, terminated, truncated, info = env.step(action)
        records.append(
            {
                "kind": "transition",
                "tick": observation["tick"],
                "action": action,
                "reward": reward,
                "terminated": terminated,
                "truncated": truncated,
                "observation": following,
                "info": info,
            }
        )
        total_reward += reward
        observation = following
    summary = {
        "kind": "summary",
        "ticks": env.tick,
        "total_reward": total_reward,
        "success": info["success"],
        "collision": info["collision"],
        "timeout": info["timeout"],
    }
    records.append(summary)
    return records, summary


def state_from_observation(observation):
    """Map the current planar sample to host FLU state; no truth or ToF payload."""
    from interface.protocol import UINT32_MAX, State

    tick, seconds = observation["tick"], observation["time_s"]
    if isinstance(tick, bool) or not isinstance(tick, int) or tick < 0:
        raise ValueError("observation tick must be a nonnegative integer")
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError("observation time must be finite and nonnegative")
    ego = np.asarray(observation["ego"])
    goal = np.asarray(observation["goal_body_m"])
    if ego.shape != (4,) or goal.shape != (2,):
        raise ValueError("observation requires planar ego and goal vectors")
    if ("ego_sample_tick" in observation) != ("ego_age_s" in observation):
        raise ValueError("ego sample tick and age must be supplied together")
    age = observation.get("ego_age_s", 0.0)
    sample_tick = observation.get("ego_sample_tick", tick)
    try:
        finite_age = (
            not isinstance(age, bool)
            and isinstance(age, (int, float))
            and math.isfinite(age)
        )
    except OverflowError:
        finite_age = False
    if (
        not finite_age
        or age < 0
        or type(sample_tick) is not int
        or not 0 <= sample_tick <= tick
    ):
        raise ValueError("invalid ego sample tick or age")
    expected_age = (tick - sample_tick) / tick * seconds if tick else 0.0
    if not math.isclose(age, expected_age, rel_tol=1e-6, abs_tol=1e-9):
        raise ValueError("ego age and sample tick disagree")
    if age >= UINT32_MAX / 1_000_000:
        raise ValueError("ego age cannot be represented by the wire contract")
    age_us = round(age * 1_000_000)
    if age_us >= UINT32_MAX:
        raise ValueError("ego age cannot be represented by the wire contract")
    return State(
        sequence=tick & UINT32_MAX,
        timestamp_us=round(seconds * 1_000_000) & UINT32_MAX,
        velocity_m_s=(float(ego[0]), 0.0, 0.0),
        angular_velocity_rad_s=(0.0, 0.0, float(ego[1])),
        goal_m=(float(goal[0]), float(goal[1]), 0.0),
        ages_us=(age_us, age_us, age_us, UINT32_MAX, UINT32_MAX),
    )


def with_wire_frames(records):
    """Return logs with exact state bytes; never fabricate model decisions."""
    from interface.protocol import (
        CRC,
        HEADER,
        PROFILE_ID,
        PROFILE_VERSION,
        PROTOCOL_VERSION,
        SCHEMA_VERSION,
        STATE,
        encode_state,
    )

    state_frame_bytes = HEADER.size + STATE.size + CRC.size
    exported = []
    for record in records:
        entry = dict(record)
        if "observation" in record:
            frame = encode_state(state_from_observation(record["observation"]))
            entry["state_frame_hex"] = frame.hex()
        if record["kind"] == "metadata":
            entry["wire_contract"] = {
                "schema": "micro-classifier/sim-wire/0",
                "protocol_version": PROTOCOL_VERSION,
                "schema_version": SCHEMA_VERSION,
                "profile_id": PROFILE_ID,
                "profile_version": PROFILE_VERSION,
                "state_frame_bytes": state_frame_bytes,
                "decision_frames": False,
                "health": "unknown, not simulated",
                "tof_history": "module-side observation only",
                "provisional": True,
            }
        exported.append(entry)
    return exported


def write_episode(path, records):
    """Write a new JSONL episode exclusively, never overwrite an existing log."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x") as stream:
        for record in records:
            stream.write(
                json.dumps(record, default=json_value, sort_keys=True, allow_nan=False)
                + "\n"
            )


def render_episode(path, records):
    """Save a headless PNG showing the actual arena, rover footprint and trajectory."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Circle

    metadata = records[0]
    figure, axes = plt.subplots(figsize=(6, 6))
    bounds = metadata["scenario"]["bounds"]
    for centre_x, centre_y, radius in metadata["scenario"]["obstacles"]:
        axes.add_patch(Circle((centre_x, centre_y), radius, color="#3b3b3b"))
    positions = np.array(
        [
            record["info"]["ground_truth"]["position_m"]
            for record in records
            if "info" in record
        ]
    )
    axes.plot(positions[:, 0], positions[:, 1], color="#247b6c", linewidth=2)
    axes.add_patch(
        Circle(
            positions[-1], metadata["config"]["radius"], facecolor="#247b6c", alpha=0.6
        )
    )
    axes.scatter(*metadata["scenario"]["goal"], marker="x", s=80, color="#bd3a4e")
    axes.set(
        xlim=(0, bounds[0]),
        ylim=(0, bounds[1]),
        aspect="equal",
        xlabel="World X (m)",
        ylabel="World Y (m)",
    )
    axes.set_title(f"{metadata['scenario']['name']}, seed {metadata['seed']}")
    figure.tight_layout()
    figure.savefig(path, dpi=120)
    plt.close(figure)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--scenario",
        choices=("clear", "obstacle", "corridor", "slalom"),
        default="clear",
    )
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--episodes", type=int, default=1)
    parser.add_argument("--policy", choices=("map", "reactive"), default="map")
    parser.add_argument("--output", type=Path, default=Path("sim/episodes"))
    parser.add_argument(
        "--config", type=Path, help="JSON overrides of simulation Config fields"
    )
    parser.add_argument(
        "--render", action="store_true", help="save a PNG trajectory for each episode"
    )
    parser.add_argument(
        "--wire",
        action="store_true",
        help="include exact provisional v0 state-frame bytes",
    )
    args = parser.parse_args()
    if args.seed < 0 or args.episodes < 1:
        parser.error("seed must be nonnegative and episodes positive")
    config = Config(**json.loads(args.config.read_text())) if args.config else Config()
    for seed in range(args.seed, args.seed + args.episodes):
        env = RoverEnv(config, make_scenario(args.scenario, seed))
        env.reset(seed=seed)
        policy = ReactivePolicy(config) if args.policy == "reactive" else None
        records, summary = rollout(env, policy)
        if args.wire:
            records = with_wire_frames(records)
        path = args.output / f"{args.scenario}-{seed:06}.jsonl"
        write_episode(path, records)
        if args.render:
            render_episode(path.with_suffix(".png"), records)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        print(
            json.dumps(
                {**summary, "seed": seed, "path": str(path), "sha256": digest},
                sort_keys=True,
            )
        )


if __name__ == "__main__":
    main()
