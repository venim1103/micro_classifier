"""Demo Task #1: deterministic rover oracle dataset, <32 KiB INT8 student training & dual export."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from export.harness_export import export_student_bundle
from interface.protocol import (
    RULES_CATALOGUE_VERSION,
    State,
    Status,
    decode_state,
    encode_decision,
    encode_state,
)
from sim.rover import Config, RoverEnv, make_scenario, state_from_observation
from sim.rules import RuleMemory, RuleSettings, decide, host_action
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


@dataclass(frozen=True)
class RoverOracleDataset:
    """Deterministic synthetic oracle rollout dataset grouped by episode."""

    inputs: np.ndarray  # [N, 132] float32
    hard_labels: dict[str, np.ndarray]  # head_name -> [N] int64
    sample_ids: tuple[str, ...]
    group_ids: tuple[str, ...]
    episode_count: int
    metadata: dict[str, Any]


def rover_task_spec() -> TaskSpec:
    """Return Demo Task #1 declarative TaskSpec: (2, 8, 8) ToF + 4 aux -> 3 catalogue-1 heads."""
    return TaskSpec(
        name=ROVER_TASK_NAME,
        input_shape=(2, 8, 8),
        aux_dim=4,
        catalogue_version=RULES_CATALOGUE_VERSION,
        heads=(
            HeadSpec(1, "path_blocked", "noul", ("false", "true")),
            HeadSpec(2, "clear_sector", "choice", ("left", "centre", "right", "none")),
            HeadSpec(3, "speed_tier", "score", ("0", "1", "2", "3")),
        ),
    )


def rover_student_spec(*, model_version: int = 1) -> StudentSpec:
    """Return a compact (<16 KiB INT8) Conv2D+MLP student preserving 4 horizontal ToF sectors."""
    return StudentSpec.conv2d_mlp(
        spatial_layers=(
            ConvLayerSpec(12, (3, 3), (1, 1), (1, 1), activation="relu", batch_norm=True),
            ConvLayerSpec(
                12, (3, 3), (2, 2), (1, 1), groups=12, activation="relu", batch_norm=True
            ),
            ConvLayerSpec(12, (1, 1), (1, 1), (0, 0), activation="relu", batch_norm=True),
            PoolLayerSpec(kernel_size=(4, 1), stride=(4, 1)),
        ),
        linear_layers=(
            LinearLayerSpec(32, activation="relu", batch_norm=True),
        ),
        has_aux=True,
        dropout=0.0,
        model_version=model_version,
    )


def observation_to_features(observation: dict[str, Any], config: Config) -> np.ndarray:
    """Pack a validated rover observation into a deterministic [132] float32 input vector.

    Layout:
      - [0..63]:   clipped ToF range / max_range in [0, 1] (0.0 where invalid)
      - [64..127]: ToF validity mask (1.0 valid, 0.0 invalid/dropout)
      - [128..131]: aux ego vector [v_x, omega_z, goal_body_x, goal_body_y]
    """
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
    features = np.concatenate((norm_ranges.ravel(), valid_mask.ravel(), ego)).astype(
        np.float32
    )
    if features.shape != (132,) or not np.isfinite(features).all():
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
) -> RoverOracleDataset:
    """Collect deterministic synthetic oracle rollout samples labeled by sim/rules.py."""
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
                        inputs_list.append(observation_to_features(module_input, config))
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
            "profiles": [p.name for p in active_profiles],
            "scenes": list(scenes),
            "seeds": list(seeds),
            "use_memory": bool(use_memory),
            "jitter_prob": float(jitter_prob),
            "sample_count": len(sample_ids),
            "episode_count": episode_count,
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
    train_config: TrainConfig | None = None,
    split_seed: int = 20261212,
    eval_golden_count: int = 16,
) -> dict[str, Any]:
    """Train Demo Task #1 <32 KiB INT8 rover student and emit dual C11 + QDQ ONNX artifacts."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    if dataset is None:
        dataset = collect_rover_oracle_dataset()

    task_spec = rover_task_spec()
    student_spec = rover_student_spec(model_version=model_version)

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

    train_dir = out / "train"
    train_digests = save_training_artifacts(result, train_dir)

    cal_inputs = select_calibration_inputs(train_split.inputs, max_samples=256)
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
    parser.add_argument("--epochs", type=int, default=40, help="Training epochs")
    parser.add_argument("--seed", type=int, default=20261212, help="Deterministic seed")
    args = parser.parse_args(argv)

    summary = train_and_export_rover_demo(
        args.output,
        train_config=TrainConfig(epochs=args.epochs, batch_size=64, lr=1e-2, seed=args.seed),
        split_seed=args.seed,
    )
    val_acc = summary["train_metrics"]["val_post_calibration"]["mean_accuracy"]
    test_acc = summary["train_metrics"]["test_post_calibration"]["mean_accuracy"]
    mem = summary["export_manifest"]["memory"]
    print(
        f"Demo Task #1 exported to {args.output}: "
        f"weights={mem['weight_bytes']} B, arena={mem['required_arena_bytes']} B, "
        f"val_acc={val_acc:.3f}, test_acc={test_acc:.3f}"
    )
    return 0


__all__ = [
    "DEFAULT_TRAIN_PROFILES",
    "DEFAULT_TRAIN_SEEDS",
    "ROVER_DEMO_SCHEMA",
    "ROVER_MODEL_NAME",
    "ROVER_TASK_NAME",
    "ROVER_WEIGHT_BUDGET_BYTES",
    "RoverOracleDataset",
    "collect_rover_oracle_dataset",
    "observation_to_features",
    "pre_inference_reject_status",
    "rover_student_spec",
    "rover_task_spec",
    "select_calibration_inputs",
    "train_and_export_rover_demo",
]


if __name__ == "__main__":
    raise SystemExit(main())
