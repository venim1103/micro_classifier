"""Multi-head student training (hard & soft targets), calibration, metrics, and checkpoints."""

import hashlib
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import torch
from torch.nn import functional as F

from train.models import (
    MicroClassifier,
    fold_student_batchnorm,
    fold_temperatures_into_heads,
)
from train.specs import HeadSpec, StudentSpec, TaskSpec
from train.splits import validate_split_manifest

CHECKPOINT_SCHEMA = "micro-classifier/student-checkpoint/1"
METRICS_SCHEMA = "micro-classifier/train-metrics/1"


@dataclass(frozen=True)
class DatasetSplit:
    """In-memory split holding input matrix and optional hard/soft per-head targets."""

    inputs: np.ndarray
    hard_labels: dict[str, np.ndarray] = field(default_factory=dict)
    soft_targets: dict[str, np.ndarray] = field(default_factory=dict)

    def validate(self, task_spec: TaskSpec) -> None:
        arr = np.asarray(self.inputs)
        if arr.ndim != 2 or arr.shape[0] == 0 or arr.shape[1] != task_spec.input_count:
            raise ValueError(
                f"inputs must have shape (N>0, {task_spec.input_count}), got {arr.shape}"
            )
        if not np.isfinite(arr).all():
            raise ValueError("inputs must be finite")
        n = arr.shape[0]
        head_map = {h.name: h for h in task_spec.heads}

        for name, labels in self.hard_labels.items():
            if name not in head_map:
                raise ValueError(f"unknown head in hard_labels: {name!r}")
            lab = np.asarray(labels)
            if lab.ndim != 1 or lab.shape[0] != n or lab.dtype.kind not in "iu":
                raise ValueError(f"hard_labels[{name!r}] must be int vector of length {n}")
            valid = lab != -1
            if valid.any():
                k = head_map[name].option_count
                if (lab[valid] < 0).any() or (lab[valid] >= k).any():
                    raise ValueError(f"hard_labels[{name!r}] out of range [-1, {k - 1}]")

        for name, probs in self.soft_targets.items():
            if name not in head_map:
                raise ValueError(f"unknown head in soft_targets: {name!r}")
            p = np.asarray(probs, dtype=np.float64)
            k = head_map[name].option_count
            if p.shape != (n, k):
                raise ValueError(f"soft_targets[{name!r}] must have shape ({n}, {k})")
            row_finite = np.isfinite(p).all(axis=1)
            if row_finite.any():
                valid_p = p[row_finite]
                if (valid_p < 0.0).any() or (valid_p > 1.0).any():
                    raise ValueError(f"soft_targets[{name!r}] must be within [0, 1]")
                if not np.allclose(valid_p.sum(axis=1), 1.0, rtol=0.0, atol=1e-5):
                    raise ValueError(f"soft_targets[{name!r}] rows must sum to 1")

        for head in task_spec.heads:
            if head.name not in self.hard_labels and head.name not in self.soft_targets:
                raise ValueError(f"head {head.name!r} has neither hard_labels nor soft_targets")


@dataclass(frozen=True)
class LossConfig:
    """Loss hyperparameters for hard-label and soft-teacher multi-head training."""

    kl_temperature: float = 2.0
    brier_weight: float = 0.0
    head_weights: dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not math.isfinite(self.kl_temperature) or self.kl_temperature <= 0.0:
            raise ValueError("kl_temperature must be finite and > 0")
        if not math.isfinite(self.brier_weight) or self.brier_weight < 0.0:
            raise ValueError("brier_weight must be finite and >= 0")


@dataclass(frozen=True)
class TrainConfig:
    """Deterministic CPU/GPU training configuration."""

    epochs: int = 30
    batch_size: int = 64
    lr: float = 1e-2
    weight_decay: float = 1e-4
    seed: int = 20261211
    normalize_inputs: bool = True
    calibrate_temperatures: bool = True
    loss: LossConfig = field(default_factory=LossConfig)

    def __post_init__(self) -> None:
        if type(self.epochs) is not int or self.epochs < 1:
            raise ValueError("epochs must be a positive integer")
        if type(self.batch_size) is not int or self.batch_size < 1:
            raise ValueError("batch_size must be a positive integer")
        if not math.isfinite(self.lr) or self.lr <= 0.0:
            raise ValueError("lr must be finite and > 0")
        if not math.isfinite(self.weight_decay) or self.weight_decay < 0.0:
            raise ValueError("weight_decay must be finite and >= 0")


@dataclass
class TrainingResult:
    """Completed training run outputs (raw + folded/calibrated models and metrics)."""

    model: MicroClassifier
    folded_model: MicroClassifier
    task_spec: TaskSpec
    student_spec: StudentSpec
    temperatures: dict[str, float]
    history: list[dict[str, float]]
    metrics: dict[str, Any]
    split_manifest: dict[str, Any] | None = None


def _two_class_logits(noul_logits: torch.Tensor) -> torch.Tensor:
    z = noul_logits.squeeze(-1)
    return torch.stack((torch.zeros_like(z), z), dim=-1)


def compute_multihead_loss(
    logits_by_head: dict[str, torch.Tensor],
    task_spec: TaskSpec,
    *,
    hard_labels: dict[str, torch.Tensor] | None = None,
    soft_targets: dict[str, torch.Tensor] | None = None,
    loss_config: LossConfig | None = None,
) -> torch.Tensor:
    """Compute weighted multi-head loss supporting hard labels and soft teacher targets."""
    cfg = LossConfig() if loss_config is None else loss_config
    hard_labels = {} if hard_labels is None else hard_labels
    soft_targets = {} if soft_targets is None else soft_targets

    first_tensor = next(iter(logits_by_head.values()))
    total_loss = torch.zeros((), dtype=first_tensor.dtype, device=first_tensor.device)
    active_heads = 0

    for head in task_spec.heads:
        logits = logits_by_head[head.name]
        weight = float(cfg.head_weights.get(head.name, 1.0))
        if weight < 0.0 or not math.isfinite(weight):
            raise ValueError(f"invalid head weight for {head.name!r}")
        if weight == 0.0:
            continue

        head_loss: torch.Tensor | None = None
        if head.name in soft_targets:
            target_p = soft_targets[head.name]
            valid = torch.isfinite(target_p).all(dim=-1)
            if valid.any():
                p_t = target_p[valid].clamp(min=1e-7)
                p_t = p_t / p_t.sum(dim=-1, keepdim=True)
                full_logits = (
                    _two_class_logits(logits[valid])
                    if head.answer_type == "noul"
                    else logits[valid]
                )
                temp = cfg.kl_temperature
                log_q = F.log_softmax(full_logits / temp, dim=-1)
                kl = F.kl_div(log_q, p_t, reduction="batchmean") * (temp * temp)
                head_loss = kl
                if cfg.brier_weight > 0.0:
                    q_probs = torch.softmax(full_logits, dim=-1)
                    brier = torch.square(q_probs - p_t).sum(dim=-1).mean()
                    head_loss = head_loss + cfg.brier_weight * brier
        elif head.name in hard_labels:
            target_y = hard_labels[head.name]
            valid = target_y >= 0
            if valid.any():
                if head.answer_type == "noul":
                    head_loss = F.binary_cross_entropy_with_logits(
                        logits[valid].squeeze(-1),
                        target_y[valid].to(dtype=logits.dtype),
                    )
                else:
                    head_loss = F.cross_entropy(logits[valid], target_y[valid].long())
                if cfg.brier_weight > 0.0:
                    full_logits = (
                        _two_class_logits(logits[valid])
                        if head.answer_type == "noul"
                        else logits[valid]
                    )
                    q_probs = torch.softmax(full_logits, dim=-1)
                    one_hot = F.one_hot(
                        target_y[valid].long(), num_classes=head.option_count
                    ).to(dtype=logits.dtype)
                    brier = torch.square(q_probs - one_hot).sum(dim=-1).mean()
                    head_loss = head_loss + cfg.brier_weight * brier

        if head_loss is not None:
            total_loss = total_loss + weight * head_loss
            active_heads += 1

    if active_heads == 0:
        raise ValueError("no valid labeled samples found across any head in batch")
    return total_loss


def evaluate_head_metrics(
    head_spec: HeadSpec,
    probabilities: np.ndarray,
    *,
    hard_labels: np.ndarray | None = None,
    soft_targets: np.ndarray | None = None,
    ece_bins: int = 10,
) -> dict[str, Any]:
    """Compute accuracy, macro-F1, NLL, Brier score, and ECE for one typed head."""
    probs = np.asarray(probabilities, dtype=np.float64)
    k = head_spec.option_count
    if probs.ndim != 2 or probs.shape[1] != k or not np.isfinite(probs).all():
        raise ValueError(f"invalid probabilities shape/values for head {head_spec.name!r}")

    if hard_labels is not None:
        raw_y = np.asarray(hard_labels, dtype=np.int64)
        mask = raw_y >= 0
        if not mask.any():
            raise ValueError(f"head {head_spec.name!r} has zero valid evaluation samples")
        y = raw_y[mask]
        p = probs[mask]
        label_mode = "hard"
        target_p = np.eye(k, dtype=np.float64)[y]
        nll_vals = -np.log(np.clip(p[np.arange(len(y)), y], 1e-12, 1.0))
    elif soft_targets is not None:
        raw_s = np.asarray(soft_targets, dtype=np.float64)
        mask = np.isfinite(raw_s).all(axis=1)
        if not mask.any():
            raise ValueError(f"head {head_spec.name!r} has zero valid soft evaluation samples")
        target_p = raw_s[mask]
        p = probs[mask]
        y = target_p.argmax(axis=1)
        label_mode = "soft"
        nll_vals = -(target_p * np.log(np.clip(p, 1e-12, 1.0))).sum(axis=1)
    else:
        raise ValueError(f"head {head_spec.name!r} requires hard_labels or soft_targets")

    preds = p.argmax(axis=1)
    correct = preds == y
    conf = p.max(axis=1)

    confusion = np.bincount(y * k + preds, minlength=k * k).reshape(k, k)
    support = confusion.sum(axis=1)
    predicted = confusion.sum(axis=0)
    f1s: list[float] = []
    for idx in range(k):
        tp = int(confusion[idx, idx])
        denom = int(support[idx] + predicted[idx])
        f1s.append((2.0 * tp / denom) if denom else 0.0)

    brier = float(np.square(p - target_p).sum(axis=1).mean())
    nll = float(nll_vals.mean())

    edges = np.arange(ece_bins + 1, dtype=np.float64) / ece_bins
    bin_ids = np.minimum(np.searchsorted(edges, conf, side="right") - 1, ece_bins - 1)
    counts = np.bincount(bin_ids, minlength=ece_bins)
    conf_sums = np.bincount(bin_ids, weights=conf, minlength=ece_bins)
    corr_sums = np.bincount(bin_ids, weights=correct, minlength=ece_bins)
    ece = 0.0
    n_valid = len(y)
    for b_idx, cnt in enumerate(counts):
        if cnt:
            ece += (int(cnt) / n_valid) * abs(
                float(corr_sums[b_idx] / cnt) - float(conf_sums[b_idx] / cnt)
            )

    return {
        "question_id": head_spec.question_id,
        "answer_type": head_spec.answer_type,
        "label_mode": label_mode,
        "sample_count": int(n_valid),
        "accuracy": float(correct.mean()),
        "macro_f1": float(sum(f1s) / k),
        "nll": nll,
        "brier": brier,
        "ece": float(ece),
    }


def evaluate_student(
    model: MicroClassifier,
    split: DatasetSplit,
    *,
    temperatures: dict[str, float] | None = None,
    ece_bins: int = 10,
) -> dict[str, Any]:
    """Evaluate all typed heads on a DatasetSplit without gradient tracking."""
    split.validate(model.task_spec)
    was_training = model.training
    model.eval()
    with torch.no_grad():
        x = torch.from_numpy(np.asarray(split.inputs, dtype=np.float32))
        probs_by_head = model.predict_probabilities(x, temperatures=temperatures)
    if was_training:
        model.train()

    per_head: dict[str, dict[str, Any]] = {}
    for head in model.task_spec.heads:
        per_head[head.name] = evaluate_head_metrics(
            head,
            probs_by_head[head.name].cpu().numpy(),
            hard_labels=split.hard_labels.get(head.name),
            soft_targets=split.soft_targets.get(head.name),
            ece_bins=ece_bins,
        )

    n_heads = len(per_head)
    return {
        "heads": per_head,
        "mean_accuracy": float(sum(m["accuracy"] for m in per_head.values()) / n_heads),
        "mean_macro_f1": float(sum(m["macro_f1"] for m in per_head.values()) / n_heads),
        "mean_nll": float(sum(m["nll"] for m in per_head.values()) / n_heads),
        "mean_brier": float(sum(m["brier"] for m in per_head.values()) / n_heads),
        "mean_ece": float(sum(m["ece"] for m in per_head.values()) / n_heads),
    }


def _fit_single_head_temperature(
    full_logits: torch.Tensor,
    *,
    hard_y: np.ndarray | None,
    soft_p: np.ndarray | None,
    log_min: float,
    log_max: float,
    max_iter: int,
) -> float:
    if hard_y is not None:
        y_np = np.asarray(hard_y, dtype=np.int64)
        mask_np = y_np >= 0
        if not mask_np.any():
            return 1.0
        valid_logits = full_logits[torch.from_numpy(mask_np)]
        valid_y = torch.from_numpy(y_np[mask_np]).long()

        def loss_fn(log_t: torch.Tensor) -> torch.Tensor:
            t = torch.exp(log_t.clamp(log_min, log_max))
            return F.cross_entropy(valid_logits / t, valid_y)
    elif soft_p is not None:
        p_np = np.asarray(soft_p, dtype=np.float64)
        mask_np = np.isfinite(p_np).all(axis=1)
        if not mask_np.any():
            return 1.0
        valid_logits = full_logits[torch.from_numpy(mask_np)]
        valid_p = torch.from_numpy(p_np[mask_np])

        def loss_fn(log_t: torch.Tensor) -> torch.Tensor:
            t = torch.exp(log_t.clamp(log_min, log_max))
            return -(valid_p * F.log_softmax(valid_logits / t, dim=-1)).sum(dim=-1).mean()
    else:
        return 1.0

    with torch.no_grad():
        base_nll = float(loss_fn(torch.zeros((), dtype=torch.float64)).item())

    log_t_param = torch.zeros((), dtype=torch.float64, requires_grad=True)
    optimizer = torch.optim.LBFGS(
        [log_t_param], lr=0.5, max_iter=max_iter, line_search_fn="strong_wolfe"
    )

    def closure() -> torch.Tensor:
        optimizer.zero_grad()
        loss = loss_fn(log_t_param)
        loss.backward()
        return loss

    optimizer.step(closure)
    with torch.no_grad():
        clamped_log_t = log_t_param.clamp(log_min, log_max)
        opt_nll = float(loss_fn(clamped_log_t).item())
        if math.isfinite(opt_nll) and opt_nll <= base_nll:
            return float(torch.exp(clamped_log_t).item())
    return 1.0


def fit_head_temperatures(
    model: MicroClassifier,
    val_split: DatasetSplit,
    *,
    min_temp: float = 0.05,
    max_temp: float = 10.0,
    max_iter: int = 100,
) -> dict[str, float]:
    """Fit one positive scalar temperature T_q per head on val_split minimizing NLL."""
    val_split.validate(model.task_spec)
    was_training = model.training
    model.eval()
    with torch.no_grad():
        x = torch.from_numpy(np.asarray(val_split.inputs, dtype=np.float32))
        logits_by_head = {k: v.detach().to(dtype=torch.float64) for k, v in model(x).items()}
    if was_training:
        model.train()

    log_min = math.log(min_temp)
    log_max = math.log(max_temp)
    temperatures: dict[str, float] = {}

    for head in model.task_spec.heads:
        raw_logits = logits_by_head[head.name]
        full_logits = (
            _two_class_logits(raw_logits) if head.answer_type == "noul" else raw_logits
        )
        temperatures[head.name] = _fit_single_head_temperature(
            full_logits,
            hard_y=val_split.hard_labels.get(head.name),
            soft_p=val_split.soft_targets.get(head.name),
            log_min=log_min,
            log_max=log_max,
            max_iter=max_iter,
        )

    return temperatures


def _split_to_tensors(
    split: DatasetSplit, task_spec: TaskSpec
) -> tuple[torch.Tensor, dict[str, torch.Tensor], dict[str, torch.Tensor]]:
    x = torch.from_numpy(np.asarray(split.inputs, dtype=np.float32))
    hard = {
        head.name: torch.from_numpy(np.asarray(split.hard_labels[head.name], dtype=np.int64))
        for head in task_spec.heads
        if head.name in split.hard_labels
    }
    soft = {
        head.name: torch.from_numpy(np.asarray(split.soft_targets[head.name], dtype=np.float32))
        for head in task_spec.heads
        if head.name in split.soft_targets
    }
    return x, hard, soft


def train_student(
    task_spec: TaskSpec,
    student_spec: StudentSpec,
    train_split: DatasetSplit,
    val_split: DatasetSplit,
    test_split: DatasetSplit | None = None,
    *,
    config: TrainConfig | None = None,
    split_manifest: dict[str, Any] | None = None,
) -> TrainingResult:
    """Train a config-driven student, fit validation temperatures, and return folded model."""
    cfg = TrainConfig() if config is None else config
    train_split.validate(task_spec)
    val_split.validate(task_spec)
    if test_split is not None:
        test_split.validate(task_spec)
    if split_manifest is not None:
        validate_split_manifest(split_manifest)

    torch.manual_seed(cfg.seed)
    rng = np.random.default_rng(cfg.seed)

    model = MicroClassifier(task_spec, student_spec)
    if cfg.normalize_inputs:
        train_x_np = np.asarray(train_split.inputs, dtype=np.float64)
        mean_np = train_x_np.mean(axis=0)
        std_np = train_x_np.std(axis=0)
        std_np = np.where(std_np < 1e-6, 1.0, std_np)
        model.set_input_normalization(
            torch.from_numpy(mean_np.astype(np.float32)),
            torch.from_numpy((1.0 / std_np).astype(np.float32)),
        )

    train_x, train_hard, train_soft = _split_to_tensors(train_split, task_spec)
    val_x, val_hard, val_soft = _split_to_tensors(val_split, task_spec)

    optimizer = torch.optim.AdamW(
        model.parameters(), lr=cfg.lr, weight_decay=cfg.weight_decay
    )

    n_train = train_x.shape[0]
    best_val_loss = float("inf")
    best_state: dict[str, torch.Tensor] | None = None
    history: list[dict[str, float]] = []

    for epoch in range(1, cfg.epochs + 1):
        model.train()
        perm = rng.permutation(n_train)
        epoch_loss_sum = 0.0
        epoch_batches = 0

        for start in range(0, n_train, cfg.batch_size):
            batch_idx = torch.from_numpy(perm[start : start + cfg.batch_size])
            if batch_idx.numel() == 1 and start > 0:
                # Avoid trailing 1-sample mini-batch failing BatchNorm during training.
                continue
            bx = train_x[batch_idx]
            b_hard = {k: v[batch_idx] for k, v in train_hard.items()}
            b_soft = {k: v[batch_idx] for k, v in train_soft.items()}

            optimizer.zero_grad()
            logits = model(bx)
            loss = compute_multihead_loss(
                logits,
                task_spec,
                hard_labels=b_hard,
                soft_targets=b_soft,
                loss_config=cfg.loss,
            )
            loss.backward()
            optimizer.step()
            epoch_loss_sum += float(loss.item())
            epoch_batches += 1

        model.eval()
        with torch.no_grad():
            val_logits = model(val_x)
            val_loss = float(
                compute_multihead_loss(
                    val_logits,
                    task_spec,
                    hard_labels=val_hard,
                    soft_targets=val_soft,
                    loss_config=cfg.loss,
                ).item()
            )
        train_loss = epoch_loss_sum / max(1, epoch_batches)
        history.append(
            {"epoch": float(epoch), "train_loss": train_loss, "val_loss": val_loss}
        )
        if val_loss < best_val_loss:
            best_val_loss = val_loss
            best_state = {k: v.detach().clone() for k, v in model.state_dict().items()}

    if best_state is not None:
        model.load_state_dict(best_state)
    model.eval()

    val_pre = evaluate_student(model, val_split)
    test_pre = evaluate_student(model, test_split) if test_split is not None else None

    if cfg.calibrate_temperatures:
        temperatures = fit_head_temperatures(model, val_split)
    else:
        temperatures = {head.name: 1.0 for head in task_spec.heads}

    bn_folded = fold_student_batchnorm(model)
    folded_model = fold_temperatures_into_heads(bn_folded, temperatures)

    val_post = evaluate_student(folded_model, val_split)
    test_post = evaluate_student(folded_model, test_split) if test_split is not None else None

    metrics: dict[str, Any] = {
        "schema": METRICS_SCHEMA,
        "task_name": task_spec.name,
        "trunk_type": student_spec.trunk_type,
        "model_version": student_spec.model_version,
        "feature_count": model.resolved.feature_count,
        "required_arena_bytes": model.resolved.required_arena_bytes,
        "qualification_flags": {
            "training_approved": False,
            "real_input_qualified": False,
            "safety_qualified": False,
            "command_admission_qualified": False,
        },
        "best_val_loss": best_val_loss,
        "temperatures": temperatures,
        "val_pre_calibration": val_pre,
        "val_post_calibration": val_post,
    }
    if test_pre is not None and test_post is not None:
        metrics["test_pre_calibration"] = test_pre
        metrics["test_post_calibration"] = test_post
    if split_manifest is not None:
        metrics["split_manifest_sha256"] = split_manifest["manifest_sha256"]

    return TrainingResult(
        model=model,
        folded_model=folded_model,
        task_spec=task_spec,
        student_spec=student_spec,
        temperatures=temperatures,
        history=history,
        metrics=metrics,
        split_manifest=split_manifest,
    )


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save_training_artifacts(
    result: TrainingResult,
    output_dir: str | Path,
) -> dict[str, str]:
    """Write split_manifest.json, metrics.json, and safe weights-only checkpoint.pt."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    written: dict[str, str] = {}

    if result.split_manifest is not None:
        validate_split_manifest(result.split_manifest)
        manifest_path = out / "split_manifest.json"
        manifest_path.write_text(
            json.dumps(result.split_manifest, indent=2, sort_keys=True, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        written["split_manifest.json"] = _sha256_file(manifest_path)

    metrics_path = out / "metrics.json"
    metrics_path.write_text(
        json.dumps(result.metrics, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    written["metrics.json"] = _sha256_file(metrics_path)

    checkpoint_payload = {
        "schema": CHECKPOINT_SCHEMA,
        "task_spec": result.task_spec.to_dict(),
        "student_spec": result.student_spec.to_dict(),
        "folded_student_spec": result.folded_model.student_spec.to_dict(),
        "temperatures": dict(result.temperatures),
        "raw_state_dict": {k: v.detach().cpu() for k, v in result.model.state_dict().items()},
        "folded_state_dict": {
            k: v.detach().cpu() for k, v in result.folded_model.state_dict().items()
        },
        "qualification_flags": dict(result.metrics["qualification_flags"]),
    }
    ckpt_path = out / "checkpoint.pt"
    torch.save(checkpoint_payload, ckpt_path)
    written["checkpoint.pt"] = _sha256_file(ckpt_path)
    return written


def load_checkpoint(
    checkpoint_path: str | Path,
    *,
    folded: bool = True,
) -> tuple[MicroClassifier, dict[str, Any]]:
    """Load a student model safely via weights_only=True and reconstruct its specs."""
    payload = torch.load(Path(checkpoint_path), map_location="cpu", weights_only=True)
    if not isinstance(payload, dict) or payload.get("schema") != CHECKPOINT_SCHEMA:
        raise ValueError(f"unsupported checkpoint schema: {payload.get('schema')!r}")
    task_spec = TaskSpec.from_dict(payload["task_spec"])
    spec_key = "folded_student_spec" if folded else "student_spec"
    state_key = "folded_state_dict" if folded else "raw_state_dict"
    student_spec = StudentSpec.from_dict(payload[spec_key])
    model = MicroClassifier(task_spec, student_spec)
    model.load_state_dict(payload[state_key])
    model.eval()
    return model, payload
