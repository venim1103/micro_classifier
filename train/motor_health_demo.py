"""Demo Task #2: non-rover 1D motor telemetry classifier proving zero-runtime-edit portability."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from export.harness_export import export_student_bundle
from train.specs import HeadSpec, StudentSpec, TaskSpec
from train.splits import make_split_manifest
from train.trainer import (
    DatasetSplit,
    LossConfig,
    TrainConfig,
    save_training_artifacts,
    train_student,
)

MOTOR_TASK_NAME = "motor_health_v1"
MOTOR_MODEL_NAME = "motor_health_v1"
MOTOR_CATALOGUE_VERSION = 2
MOTOR_WEIGHT_BUDGET_BYTES = 8 * 1024
MOTOR_DEMO_SCHEMA = "micro-classifier/motor-health-demo-run/1"

TELEMETRY_CHANNELS: tuple[str, ...] = (
    "vib_low_g",
    "vib_mid_g",
    "vib_high_g",
    "vib_kurtosis",
    "phase_a_rms",
    "phase_b_rms",
    "phase_c_rms",
    "phase_imbalance",
    "bearing_temp_c",
    "stator_temp_c",
    "thermal_slope",
    "rpm_norm",
    "torque_slip",
    "bus_voltage_norm",
    "bus_ripple",
    "acoustic_peak",
)


@dataclass(frozen=True)
class MotorHealthDataset:
    """Deterministic synthetic 1D motor telemetry dataset grouped by motor unit."""

    inputs: np.ndarray  # [N, 16] float32
    hard_labels: dict[str, np.ndarray]  # head_name -> [N] int64
    sample_ids: tuple[str, ...]
    group_ids: tuple[str, ...]
    unit_count: int
    metadata: dict[str, Any]


def motor_health_task_spec() -> TaskSpec:
    """Return Demo Task #2 TaskSpec: 16D telemetry -> 4 non-rover heads (catalogue 2)."""
    return TaskSpec(
        name=MOTOR_TASK_NAME,
        input_shape=(len(TELEMETRY_CHANNELS),),
        aux_dim=0,
        catalogue_version=MOTOR_CATALOGUE_VERSION,
        heads=(
            HeadSpec(10, "fault_present", "noul", ("nominal", "fault")),
            HeadSpec(11, "fault_subsystem", "choice", ("none", "bearing", "winding")),
            HeadSpec(12, "severity_level", "score", ("0", "1", "2", "3", "4")),
            HeadSpec(
                13,
                "action_window",
                "choice",
                ("continue", "inspect", "derate", "shutdown"),
            ),
        ),
    )


def motor_health_student_spec(*, model_version: int = 1) -> StudentSpec:
    """Return a pure INT8 MLP trunk (16 -> 32 -> 24, 3,156 B total, 64 B arena)."""
    return StudentSpec.mlp(
        hidden_dims=(32, 24),
        batch_norm=True,
        dropout=0.0,
        final_activation="relu",
        model_version=model_version,
    )


def generate_motor_health_dataset(
    *,
    num_units: int = 120,
    samples_per_unit: int = 20,
    seed: int = 20261212,
) -> MotorHealthDataset:
    """Generate deterministic synthetic 16-channel motor telemetry grouped by unit ID."""
    if type(num_units) is not int or num_units < 3:
        raise ValueError("num_units must be an integer >= 3")
    if type(samples_per_unit) is not int or samples_per_unit < 1:
        raise ValueError("samples_per_unit must be a positive integer")

    rng = np.random.default_rng(seed)
    n_samples = num_units * samples_per_unit
    inputs = np.empty((n_samples, len(TELEMETRY_CHANNELS)), dtype=np.float32)
    fault_present = np.empty(n_samples, dtype=np.int64)
    fault_subsystem = np.empty(n_samples, dtype=np.int64)
    severity_level = np.empty(n_samples, dtype=np.int64)
    action_window = np.empty(n_samples, dtype=np.int64)
    sample_ids: list[str] = []
    group_ids: list[str] = []

    row = 0
    for unit_idx in range(num_units):
        unit_id = f"unit_{unit_idx:03d}"
        unit_bias = rng.normal(0.0, 0.015, size=len(TELEMETRY_CHANNELS))
        for snap_idx in range(samples_per_unit):
            load = float(rng.uniform(0.20, 1.00))
            rpm = float(rng.uniform(0.30, 1.00))
            # Cycle regimes deterministically across snapshots so every unit covers modes.
            regime = int((unit_idx + snap_idx) % 3)
            if regime == 0:
                sev = 0
                sev_b = 0.0
                sev_w = 0.0
                slope_surge = 0.0
            else:
                sev = int(rng.integers(1, 5))
                sev_norm = sev / 4.0
                sev_b = sev_norm if regime == 1 else 0.0
                sev_w = sev_norm if regime == 2 else 0.0
                if sev == 2:
                    slope_surge = 0.45 if float(rng.random()) < 0.5 else 0.0
                elif sev == 3:
                    slope_surge = 0.50 if float(rng.random()) < 0.5 else 0.0
                elif sev == 4:
                    slope_surge = 0.55
                else:
                    slope_surge = 0.0

            sev_total = sev / 4.0
            base = np.array(
                [
                    0.15 + 0.20 * load + 0.10 * rpm + 0.12 * sev_b,
                    0.12 + 0.15 * rpm + 0.28 * sev_b + 0.06 * sev_w,
                    0.10 + 0.10 * rpm + 0.58 * sev_b,
                    0.15 + 0.52 * sev_b + 0.10 * (sev_b**2),
                    0.25 + 0.45 * load + 0.38 * sev_w + 0.08 * sev_b,
                    0.25 + 0.45 * load + 0.16 * sev_w + 0.08 * sev_b,
                    0.25 + 0.45 * load + 0.05 * sev_w + 0.08 * sev_b,
                    0.04 + 0.60 * sev_w,
                    0.20 + 0.15 * load + 0.55 * sev_b + 0.08 * sev_w,
                    0.22 + 0.20 * load + 0.08 * sev_b + 0.55 * sev_w,
                    0.05 + 0.10 * load + 0.18 * sev_total + slope_surge,
                    rpm,
                    0.10 + 0.25 * load + 0.15 * sev_b + 0.22 * sev_w,
                    0.90 - 0.08 * load - 0.16 * sev_w,
                    0.05 + 0.05 * load + 0.54 * sev_w,
                    0.12 + 0.12 * rpm + 0.50 * sev_b + 0.10 * sev_w,
                ],
                dtype=np.float64,
            )
            noisy = base + unit_bias + rng.normal(0.0, 0.025, size=len(TELEMETRY_CHANNELS))
            inputs[row] = noisy.astype(np.float32)

            fault_present[row] = 0 if sev == 0 else 1
            fault_subsystem[row] = regime
            severity_level[row] = sev
            if sev == 0:
                act = 0
            elif sev == 1:
                act = 1
            elif sev == 2:
                act = 1 if slope_surge == 0.0 else 2
            elif sev == 3:
                act = 2 if slope_surge == 0.0 else 3
            else:
                act = 3
            action_window[row] = act

            sample_ids.append(f"{unit_id}:s{snap_idx:03d}")
            group_ids.append(unit_id)
            row += 1

    return MotorHealthDataset(
        inputs=np.ascontiguousarray(inputs, dtype=np.float32),
        hard_labels={
            "fault_present": fault_present,
            "fault_subsystem": fault_subsystem,
            "severity_level": severity_level,
            "action_window": action_window,
        },
        sample_ids=tuple(sample_ids),
        group_ids=tuple(group_ids),
        unit_count=num_units,
        metadata={
            "num_units": num_units,
            "samples_per_unit": samples_per_unit,
            "sample_count": n_samples,
            "seed": seed,
            "channels": list(TELEMETRY_CHANNELS),
        },
    )


def _subset_split(dataset: MotorHealthDataset, indices: Sequence[int]) -> DatasetSplit:
    idx = np.asarray(indices, dtype=np.int64)
    return DatasetSplit(
        inputs=dataset.inputs[idx],
        hard_labels={k: v[idx] for k, v in dataset.hard_labels.items()},
    )


def select_calibration_inputs(
    train_inputs: np.ndarray, *, max_samples: int = 256
) -> np.ndarray:
    """Deterministically select evenly spaced calibration samples across training rows."""
    n = train_inputs.shape[0]
    if n <= max_samples:
        return np.ascontiguousarray(train_inputs, dtype=np.float32)
    idx = np.linspace(0, n - 1, max_samples, dtype=np.int64)
    return np.ascontiguousarray(train_inputs[idx], dtype=np.float32)


def train_and_export_motor_health_demo(
    output_dir: str | Path,
    *,
    dataset: MotorHealthDataset | None = None,
    model_name: str = MOTOR_MODEL_NAME,
    model_version: int = 1,
    train_config: TrainConfig | None = None,
    split_seed: int = 20261212,
    eval_golden_count: int = 16,
) -> dict[str, Any]:
    """Train Demo Task #2 non-rover INT8 MLP student and emit dual C11 + QDQ ONNX artifacts."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    if dataset is None:
        dataset = generate_motor_health_dataset(seed=split_seed)

    task_spec = motor_health_task_spec()
    student_spec = motor_health_student_spec(model_version=model_version)

    split_manifest = make_split_manifest(
        dataset.sample_ids,
        group_ids=dataset.group_ids,
        ratios=(0.7, 0.15, 0.15),
        seed=split_seed,
        task_name=task_spec.name,
    )
    train_split = _subset_split(dataset, split_manifest["splits"]["train"]["indices"])
    val_split = _subset_split(dataset, split_manifest["splits"]["val"]["indices"])
    test_split = _subset_split(dataset, split_manifest["splits"]["test"]["indices"])

    cfg = (
        TrainConfig(
            epochs=35,
            batch_size=64,
            lr=1e-2,
            weight_decay=1e-4,
            seed=split_seed,
            normalize_inputs=True,
            calibrate_temperatures=True,
            loss=LossConfig(
                brier_weight=0.1,
                head_weights={
                    "fault_present": 1.25,
                    "fault_subsystem": 1.25,
                    "severity_level": 1.0,
                    "action_window": 1.0,
                },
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
    if weight_bytes >= MOTOR_WEIGHT_BUDGET_BYTES:
        raise ValueError(
            f"exported student weights ({weight_bytes} B) exceed "
            f"budget ({MOTOR_WEIGHT_BUDGET_BYTES} B)"
        )

    summary = {
        "schema": MOTOR_DEMO_SCHEMA,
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
    (out / "motor_health_demo_summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Train and dual-export Demo Task #2 non-rover motor telemetry classifier."
    )
    parser.add_argument("--output", type=Path, required=True, help="Output directory")
    parser.add_argument("--num-units", type=int, default=120, help="Synthetic motor units")
    parser.add_argument(
        "--samples-per-unit", type=int, default=20, help="Telemetry snapshots per unit"
    )
    parser.add_argument("--epochs", type=int, default=35, help="Training epochs")
    parser.add_argument("--seed", type=int, default=20261212, help="Deterministic seed")
    args = parser.parse_args(argv)

    dataset = generate_motor_health_dataset(
        num_units=args.num_units,
        samples_per_unit=args.samples_per_unit,
        seed=args.seed,
    )
    summary = train_and_export_motor_health_demo(
        args.output,
        dataset=dataset,
        train_config=TrainConfig(epochs=args.epochs, batch_size=64, lr=1e-2, seed=args.seed),
        split_seed=args.seed,
    )
    val_acc = summary["train_metrics"]["val_post_calibration"]["mean_accuracy"]
    test_acc = summary["train_metrics"]["test_post_calibration"]["mean_accuracy"]
    mem = summary["export_manifest"]["memory"]
    print(
        f"Demo Task #2 (motor_health_v1) exported to {args.output}: "
        f"weights={mem['weight_bytes']} B, arena={mem['required_arena_bytes']} B, "
        f"val_acc={val_acc:.3f}, test_acc={test_acc:.3f}"
    )
    return 0


__all__ = [
    "MOTOR_CATALOGUE_VERSION",
    "MOTOR_DEMO_SCHEMA",
    "MOTOR_MODEL_NAME",
    "MOTOR_TASK_NAME",
    "MOTOR_WEIGHT_BUDGET_BYTES",
    "TELEMETRY_CHANNELS",
    "MotorHealthDataset",
    "generate_motor_health_dataset",
    "motor_health_student_spec",
    "motor_health_task_spec",
    "select_calibration_inputs",
    "train_and_export_motor_health_demo",
]


if __name__ == "__main__":
    raise SystemExit(main())
