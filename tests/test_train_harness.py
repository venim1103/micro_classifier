"""Unit tests for Slice 1: STM32 micro-classifier student family, training & calibration."""

import json

import numpy as np
import pytest
import torch

from train import (
    NN_MAX_FEATURES,
    NN_MAX_HEADS,
    NN_MAX_LAYERS,
    NN_MAX_TENSOR_ELEMS,
    ConvLayerSpec,
    DatasetSplit,
    HeadSpec,
    LinearLayerSpec,
    LossConfig,
    MicroClassifier,
    PoolLayerSpec,
    StudentSpec,
    TaskSpec,
    TrainConfig,
    evaluate_head_abstention,
    evaluate_student,
    fit_head_temperatures,
    fold_student_batchnorm,
    fold_temperatures_into_heads,
    load_checkpoint,
    make_split_manifest,
    normalized_choice_margin,
    resolve_architecture,
    save_training_artifacts,
    train_student,
    validate_split_manifest,
)


def _three_question_heads() -> tuple[HeadSpec, ...]:
    return (
        HeadSpec(1, "path_blocked", "noul", ("false", "true")),
        HeadSpec(2, "clear_sector", "choice", ("left", "centre", "right", "none")),
        HeadSpec(3, "speed_tier", "score", ("0", "1", "2", "3")),
    )


def test_spec_validation_enforces_stm32_v0_bounds():
    heads = _three_question_heads()
    mlp_task = TaskSpec("synthetic_mlp", (16,), heads)
    mlp_spec = StudentSpec.mlp((64, 32), batch_norm=True)
    resolved = resolve_architecture(mlp_task, mlp_spec)
    assert resolved.feature_count == 32
    assert resolved.spatial_layer_count == 0
    assert resolved.required_arena_bytes == 128

    # Rover-like dual-branch Conv2D + Aux MLP: (2, 8, 8) + 4 aux -> 32 features
    rover_task = TaskSpec("rover_demo", (2, 8, 8), heads, aux_dim=4)
    rover_spec = StudentSpec.conv2d_mlp(
        spatial_layers=(
            ConvLayerSpec(16, (3, 3), (1, 1), (1, 1), batch_norm=True),
            ConvLayerSpec(16, (3, 3), (2, 2), (1, 1), groups=16, batch_norm=True),
            ConvLayerSpec(24, (1, 1), (1, 1), (0, 0), batch_norm=True),
            PoolLayerSpec(global_pool=True),
        ),
        linear_layers=(LinearLayerSpec(32, batch_norm=True),),
        has_aux=True,
    )
    rover_resolved = resolve_architecture(rover_task, rover_spec)
    assert rover_resolved.spatial_layer_count == 4
    assert rover_resolved.spatial_out_features == 24
    assert rover_resolved.feature_count == 32
    assert rover_resolved.layers[-1].in_c == 28  # 24 spatial + 4 aux
    assert rover_resolved.max_tensor_elems == 16 * 8 * 8

    # Direct-concat aux mode (spatial_layer_count == layer_count, no post linear)
    direct_spec = StudentSpec.conv2d_mlp(
        spatial_layers=(
            ConvLayerSpec(12, (3, 3), (1, 1), (1, 1)),
            PoolLayerSpec(global_pool=True),
        ),
        linear_layers=(),
        has_aux=True,
    )
    direct_resolved = resolve_architecture(rover_task, direct_spec)
    assert direct_resolved.feature_count == 16  # 12 + 4

    # Feature count > 256 rejected
    with pytest.raises(ValueError, match="feature_count"):
        resolve_architecture(mlp_task, StudentSpec.mlp((NN_MAX_FEATURES + 1,)))

    # Too many layers rejected
    with pytest.raises(ValueError, match="total trunk layers"):
        StudentSpec.mlp(tuple([16] * (NN_MAX_LAYERS + 1)))

    # Too many heads rejected
    too_many_heads = tuple(
        HeadSpec(i + 1, f"q{i}", "noul", ("no", "yes")) for i in range(NN_MAX_HEADS + 1)
    )
    with pytest.raises(ValueError, match="head count"):
        TaskSpec("bad_heads", (8,), too_many_heads)

    # Noul with != 2 options rejected
    with pytest.raises(ValueError, match="noul"):
        HeadSpec(1, "bad_noul", "noul", ("a", "b", "c"))

    # Option count > 5 rejected
    with pytest.raises(ValueError, match="option count"):
        HeadSpec(1, "bad_choice", "choice", ("a", "b", "c", "d", "e", "f"))

    # Intermediate tensor > NN_MAX_TENSOR_ELEMS rejected
    big_conv_spec = StudentSpec.conv2d_mlp(
        spatial_layers=(
            ConvLayerSpec(NN_MAX_TENSOR_ELEMS // 64 + 1, (3, 3), (1, 1), (1, 1)),
            PoolLayerSpec(global_pool=True),
        ),
        has_aux=True,
    )
    with pytest.raises(ValueError, match="exceed"):
        resolve_architecture(rover_task, big_conv_spec)

    # Invalid conv groups rejected
    bad_group_spec = StudentSpec.conv2d_mlp(
        spatial_layers=(
            ConvLayerSpec(8, (3, 3), (1, 1), (1, 1), groups=3),
            PoolLayerSpec(global_pool=True),
        ),
        has_aux=True,
    )
    with pytest.raises(ValueError, match="groups"):
        resolve_architecture(rover_task, bad_group_spec)

    # 1D task with aux_dim > 0 rejected
    with pytest.raises(ValueError, match="aux_dim"):
        TaskSpec("bad_aux", (16,), heads, aux_dim=2)


def test_split_manifest_determinism_and_overlap_rejection():
    sample_ids = [f"ep{i // 4}_t{i % 4}" for i in range(40)]
    group_ids = [f"ep{i // 4}" for i in range(40)]

    m1 = make_split_manifest(sample_ids, group_ids=group_ids, seed=42, task_name="demo")
    m2 = make_split_manifest(sample_ids, group_ids=group_ids, seed=42, task_name="demo")
    assert m1 == m2
    assert m1["qualification_flags"]["training_approved"] is False

    audit = validate_split_manifest(m1, expected_sha256=m1["manifest_sha256"])
    assert audit["valid"] is True
    assert audit["total_samples"] == 40

    # Zero group overlap across splits
    train_g = set(m1["splits"]["train"]["groups"])
    val_g = set(m1["splits"]["val"]["groups"])
    test_g = set(m1["splits"]["test"]["groups"])
    assert train_g.isdisjoint(val_g)
    assert train_g.isdisjoint(test_g)
    assert val_g.isdisjoint(test_g)

    # Tampered SHA-256 rejected
    tampered = json.loads(json.dumps(m1))
    tampered["splits"]["val"]["sample_ids"][0] = m1["splits"]["train"]["sample_ids"][0]
    with pytest.raises(ValueError, match="SHA-256"):
        validate_split_manifest(tampered)

    # Re-hashed overlap still caught by overlap check
    from train.splits import _canonical_sha256

    tampered["splits"]["val"]["ids_sha256"] = _canonical_sha256(
        tampered["splits"]["val"]["sample_ids"]
    )
    body = {k: v for k, v in tampered.items() if k != "manifest_sha256"}
    tampered["manifest_sha256"] = _canonical_sha256(body)
    with pytest.raises(ValueError, match="overlap"):
        validate_split_manifest(tampered)


def test_batchnorm_and_temperature_folding_exactness():
    torch.manual_seed(7)
    heads = _three_question_heads()
    task = TaskSpec("fold_check", (2, 8, 8), heads, aux_dim=4)
    student = StudentSpec.conv2d_mlp(
        spatial_layers=(
            ConvLayerSpec(8, (3, 3), (1, 1), (1, 1), batch_norm=True),
            ConvLayerSpec(8, (3, 3), (2, 2), (1, 1), groups=8, batch_norm=True),
            PoolLayerSpec(kernel_size=(2, 2), stride=(2, 2)),
            ConvLayerSpec(12, (1, 1), (1, 1), (0, 0), batch_norm=True),
            PoolLayerSpec(global_pool=True),
        ),
        linear_layers=(
            LinearLayerSpec(24, activation="relu", batch_norm=True),
            LinearLayerSpec(16, activation="none", batch_norm=True),
        ),
        has_aux=True,
        dropout=0.2,
    )
    model = MicroClassifier(task, student)
    # Run several training forward passes to populate non-trivial BN running stats.
    model.train()
    for _ in range(5):
        _ = model(torch.randn(16, task.input_count) * 2.5 + 0.7)
    with torch.no_grad():
        for module in model.modules():
            if isinstance(module, (torch.nn.BatchNorm1d, torch.nn.BatchNorm2d)):
                module.weight.uniform_(0.4, 1.8)
                module.bias.uniform_(-0.5, 0.5)

    model.eval()
    folded = fold_student_batchnorm(model)
    assert not any(
        isinstance(m, (torch.nn.BatchNorm1d, torch.nn.BatchNorm2d, torch.nn.Dropout))
        for m in folded.modules()
    )

    test_x = torch.randn(12, task.input_count)
    with torch.no_grad():
        f_ref = model.extract_features(test_x)
        f_fold = folded.extract_features(test_x)
        assert float((f_ref - f_fold).abs().max().item()) < 1e-6

        l_ref = model(test_x)
        l_fold = folded(test_x)
        for head in heads:
            assert float((l_ref[head.name] - l_fold[head.name]).abs().max().item()) < 1e-6

    # Temperature folding exactness
    temps = {"path_blocked": 1.75, "clear_sector": 0.65, "speed_tier": 2.3}
    t_folded = fold_temperatures_into_heads(folded, temps)
    with torch.no_grad():
        p_ref = folded.predict_probabilities(test_x, temperatures=temps)
        p_fold = t_folded.predict_probabilities(test_x)
        for head in heads:
            assert float((p_ref[head.name] - p_fold[head.name]).abs().max().item()) < 1e-6


def test_mlp_hard_label_training_convergence_and_artifacts(tmp_path):
    rng = np.random.default_rng(20261211)
    n_total = 600
    x = rng.normal(0.0, 1.0, size=(n_total, 8)).astype(np.float32)

    # Clean separable synthetic rules for 3 typed heads
    blocked = (x[:, 0] + 0.8 * x[:, 1] > 0.1).astype(np.int64)
    sector = np.where(
        blocked == 1,
        3,
        np.where(x[:, 2] > 0.5, 0, np.where(x[:, 2] < -0.5, 2, 1)),
    ).astype(np.int64)
    score_val = x[:, 3] - 0.5 * x[:, 0]
    speed_tier = np.digitize(score_val, bins=[-0.7, 0.0, 0.7]).astype(np.int64)
    # Exercise masked (-1) labels on a small subset of training speed_tier
    masked_tier = speed_tier.copy()
    masked_tier[:12] = -1

    sample_ids = [f"s{i:04d}" for i in range(n_total)]
    manifest = make_split_manifest(sample_ids, seed=101, task_name="synthetic_mlp")

    def make_split(name: str, use_masked: bool = False) -> DatasetSplit:
        idxs = manifest["splits"][name]["indices"]
        return DatasetSplit(
            inputs=x[idxs],
            hard_labels={
                "path_blocked": blocked[idxs],
                "clear_sector": sector[idxs],
                "speed_tier": (masked_tier if use_masked else speed_tier)[idxs],
            },
        )

    task = TaskSpec("synthetic_mlp", (8,), _three_question_heads())
    student = StudentSpec.mlp((48, 24), batch_norm=True, dropout=0.05)
    result = train_student(
        task,
        student,
        make_split("train", use_masked=True),
        make_split("val"),
        make_split("test"),
        config=TrainConfig(epochs=60, batch_size=32, lr=1e-2, seed=101),
        split_manifest=manifest,
    )

    assert result.history[-1]["train_loss"] < result.history[0]["train_loss"] * 0.4
    assert result.metrics["val_post_calibration"]["mean_accuracy"] >= 0.88
    assert result.metrics["test_post_calibration"]["mean_accuracy"] >= 0.85
    assert (
        result.metrics["val_post_calibration"]["mean_nll"]
        <= result.metrics["val_pre_calibration"]["mean_nll"] + 1e-6
    )
    assert all(v is False for v in result.metrics["qualification_flags"].values())

    artifact_dir = tmp_path / "mlp_run"
    digests = save_training_artifacts(result, artifact_dir)
    assert set(digests) == {"split_manifest.json", "metrics.json", "checkpoint.pt"}
    # Strict JSON check
    loaded_metrics = json.loads((artifact_dir / "metrics.json").read_text(encoding="utf-8"))
    assert loaded_metrics["schema"] == "micro-classifier/train-metrics/1"

    reloaded, payload = load_checkpoint(artifact_dir / "checkpoint.pt", folded=True)
    assert payload["schema"] == "micro-classifier/student-checkpoint/1"
    probe_x = torch.from_numpy(x[:8])
    with torch.no_grad():
        orig_out = result.folded_model(probe_x)
        load_out = reloaded(probe_x)
        for head in task.heads:
            assert torch.equal(orig_out[head.name], load_out[head.name])


def test_conv2d_mlp_soft_teacher_and_mixed_supervision_convergence():
    rng = np.random.default_rng(20261212)
    n_total = 320
    # (2, 8, 8) spatial grid + 4 aux features (Demo Task #1 shape)
    grid = rng.normal(0.0, 0.3, size=(n_total, 2, 8, 8)).astype(np.float32)
    aux = rng.normal(0.0, 1.0, size=(n_total, 4)).astype(np.float32)

    # Plant clear spatial obstacle signal in left/centre/right columns
    center_obs = rng.integers(0, 2, size=n_total)
    left_obs = rng.integers(0, 2, size=n_total)
    right_obs = rng.integers(0, 2, size=n_total)
    for i in range(n_total):
        if center_obs[i]:
            grid[i, 0, 2:6, 3:5] += 2.5
        if left_obs[i]:
            grid[i, 0, 2:6, 0:2] += 2.5
        if right_obs[i]:
            grid[i, 0, 2:6, 6:8] += 2.5

    flat_inputs = np.concatenate((grid.reshape(n_total, -1), aux), axis=1)

    # Soft teacher distributions for path_blocked (noul) and clear_sector (choice)
    p_blk_true = np.where(center_obs == 1, 0.92, 0.08)
    soft_blocked = np.stack((1.0 - p_blk_true, p_blk_true), axis=1).astype(np.float32)

    sector_idx = np.where(
        center_obs == 0,
        1,
        np.where(left_obs == 0, 0, np.where(right_obs == 0, 2, 3)),
    )
    soft_sector = np.full((n_total, 4), 0.04, dtype=np.float32)
    soft_sector[np.arange(n_total), sector_idx] = 0.88

    # Hard oracle labels for speed_tier (score) combining grid + aux[0]
    hard_tier = np.where(
        center_obs == 1, 0, np.where(aux[:, 0] > 0.4, 3, np.where(aux[:, 0] > -0.4, 2, 1))
    ).astype(np.int64)

    manifest = make_split_manifest(
        [f"g{i:04d}" for i in range(n_total)],
        group_ids=[f"ep{i // 8}" for i in range(n_total)],
        seed=202,
        task_name="rover_soft_demo",
    )

    def make_split(name: str) -> DatasetSplit:
        idxs = manifest["splits"][name]["indices"]
        return DatasetSplit(
            inputs=flat_inputs[idxs],
            hard_labels={"speed_tier": hard_tier[idxs]},
            soft_targets={
                "path_blocked": soft_blocked[idxs],
                "clear_sector": soft_sector[idxs],
            },
        )

    task = TaskSpec("rover_soft_demo", (2, 8, 8), _three_question_heads(), aux_dim=4)
    student = StudentSpec.conv2d_mlp(
        spatial_layers=(
            ConvLayerSpec(12, (3, 3), (1, 1), (1, 1), batch_norm=True),
            ConvLayerSpec(12, (3, 3), (2, 2), (1, 1), groups=12, batch_norm=True),
            ConvLayerSpec(16, (1, 1), (1, 1), (0, 0), batch_norm=True),
            PoolLayerSpec(global_pool=True),
        ),
        linear_layers=(LinearLayerSpec(24, activation="relu", batch_norm=True),),
        has_aux=True,
    )

    result = train_student(
        task,
        student,
        make_split("train"),
        make_split("val"),
        make_split("test"),
        config=TrainConfig(
            epochs=35,
            batch_size=32,
            lr=1.5e-2,
            seed=202,
            loss=LossConfig(kl_temperature=2.0, brier_weight=0.25),
        ),
        split_manifest=manifest,
    )

    assert result.history[-1]["train_loss"] < result.history[0]["train_loss"] * 0.35
    assert result.metrics["val_post_calibration"]["mean_accuracy"] >= 0.85
    assert result.metrics["test_post_calibration"]["mean_accuracy"] >= 0.82
    assert (
        result.metrics["val_post_calibration"]["heads"]["path_blocked"]["label_mode"] == "soft"
    )
    assert (
        result.metrics["val_post_calibration"]["heads"]["speed_tier"]["label_mode"] == "hard"
    )
    assert (
        result.metrics["val_post_calibration"]["mean_nll"]
        <= result.metrics["val_pre_calibration"]["mean_nll"] + 1e-6
    )


def _make_fixed_logit_student(
    logits_choice: np.ndarray,
    logits_noul: np.ndarray,
) -> tuple[MicroClassifier, np.ndarray]:
    """Build a tiny linear MicroClassifier whose heads emit exact caller-specified logits."""
    heads = (
        HeadSpec(1, "flag", "noul", ("false", "true")),
        HeadSpec(2, "mode", "choice", ("a", "b", "c")),
    )
    # Input vector encodes desired logits directly: x = [z_noul, z_a, z_b, z_c]
    task = TaskSpec("fixed_logits", (4,), heads)
    spec = StudentSpec.mlp((4,), final_activation="none", batch_norm=False)
    model = MicroClassifier(task, spec)
    with torch.no_grad():
        trunk_linear = model.linear_blocks[0].linear
        trunk_linear.weight.copy_(torch.eye(4))
        trunk_linear.bias.zero_()

        noul_head = model.heads[0]
        noul_head.weight.zero_()
        noul_head.weight[0, 0] = 1.0
        noul_head.bias.zero_()

        choice_head = model.heads[1]
        choice_head.weight.zero_()
        choice_head.weight[0, 1] = 1.0
        choice_head.weight[1, 2] = 1.0
        choice_head.weight[2, 3] = 1.0
        choice_head.bias.zero_()
    model.eval()
    x = np.concatenate((logits_noul[:, None], logits_choice), axis=1).astype(np.float32)
    return model, x


def test_fit_head_temperatures_defaults_to_min_temp_1_and_handles_off_one_bounds():
    # Separable 100%-accurate noul head (would drive unconstrained T -> 0) paired with an
    # overconfident choice head (7/10 right with sharp logit gap 5.0 -> optimal T > 1.5).
    n = 10
    logits_noul = np.array([1.5 if i % 2 == 0 else -1.5 for i in range(n)], dtype=np.float32)
    y_noul = np.array([1 if i % 2 == 0 else 0 for i in range(n)], dtype=np.int64)

    logits_choice = np.tile(np.array([5.0, 0.0, -1.0], dtype=np.float32), (n, 1))
    y_choice = np.array([0] * 7 + [1] * 3, dtype=np.int64)

    model, x = _make_fixed_logit_student(logits_choice, logits_noul)
    val = DatasetSplit(inputs=x, hard_labels={"flag": y_noul, "mode": y_choice})

    pre = evaluate_student(model, val)
    temps = fit_head_temperatures(model, val)
    post = evaluate_student(model, val, temperatures=temps)

    # Default min_temp=1.0 prevents separable head weight blow-up.
    assert temps["flag"] == pytest.approx(1.0)
    # Overconfident head softens to reduce NLL, ECE, and Brier while preserving accuracy.
    assert temps["mode"] > 1.5
    assert post["heads"]["mode"]["nll"] < pre["heads"]["mode"]["nll"]
    assert post["heads"]["mode"]["ece"] < pre["heads"]["mode"]["ece"]
    assert post["heads"]["mode"]["brier"] < pre["heads"]["mode"]["brier"]
    assert post["heads"]["mode"]["accuracy"] == pytest.approx(pre["heads"]["mode"]["accuracy"])
    assert post["mean_nll"] <= pre["mean_nll"] + 1e-9

    # Explicit opt-in min_temp < 1.0 still sharpens separable head when requested.
    sharpened = fit_head_temperatures(model, val, min_temp=0.25, max_temp=5.0)
    assert sharpened["flag"] == pytest.approx(0.25)

    # Off-1.0 intervals (1.0 outside [min_temp, max_temp]) must converge inside bounds.
    high_bounds = fit_head_temperatures(model, val, min_temp=2.0, max_temp=8.0)
    assert 2.0 <= high_bounds["flag"] <= 8.0
    assert high_bounds["flag"] == pytest.approx(2.0)
    assert 2.0 < high_bounds["mode"] < 8.0

    low_bounds = fit_head_temperatures(model, val, min_temp=0.2, max_temp=0.5)
    assert low_bounds["flag"] == pytest.approx(0.2)
    assert low_bounds["mode"] == pytest.approx(0.5)

    pinned = fit_head_temperatures(model, val, min_temp=2.5, max_temp=2.5)
    assert pinned["flag"] == pytest.approx(2.5)
    assert pinned["mode"] == pytest.approx(2.5)

    # Validation errors on invalid bounds / TrainConfig bounds.
    for kwargs in (
        {"min_temp": 0.0},
        {"min_temp": -1.0},
        {"min_temp": float("nan")},
        {"min_temp": True},
        {"min_temp": 3.0, "max_temp": 2.0},
        {"max_temp": float("inf")},
        {"max_iter": 0},
        {"max_iter": True},
    ):
        with pytest.raises(ValueError):
            fit_head_temperatures(model, val, **kwargs)

    with pytest.raises(ValueError, match="calibration_min_temp"):
        TrainConfig(calibration_min_temp=0.0)
    with pytest.raises(ValueError, match="calibration_max_temp"):
        TrainConfig(calibration_min_temp=3.0, calibration_max_temp=2.0)


def test_normalized_choice_margin_and_evaluate_head_abstention():
    # 1D and 2D normalized choice margins.
    assert float(normalized_choice_margin(np.array([0.5, 0.5]))) == pytest.approx(0.0)
    assert float(normalized_choice_margin(np.array([1.0, 0.0]))) == pytest.approx(1.0)
    assert float(normalized_choice_margin(np.array([0.75, 0.25]))) == pytest.approx(0.5)

    probs_4 = np.array(
        [
            [0.91, 0.03, 0.03, 0.03],  # correct, high margin (0.88)
            [0.40, 0.30, 0.20, 0.10],  # wrong, low margin (0.20)
            [0.70, 0.10, 0.10, 0.10],  # correct, medium margin (0.60)
            [0.25, 0.25, 0.25, 0.25],  # masked (-1) sample ignored
        ],
        dtype=np.float64,
    )
    margins = normalized_choice_margin(probs_4)
    assert margins.shape == (4,)
    assert margins == pytest.approx([0.88, 0.20, 0.60, 0.0])

    head = HeadSpec(2, "clear_sector", "choice", ("left", "centre", "right", "none"))
    hard_y = np.array([0, 1, 0, -1], dtype=np.int64)
    abstain = evaluate_head_abstention(
        head,
        probs_4,
        hard_labels=hard_y,
        min_margin=0.50,
    )
    assert abstain["label_mode"] == "hard"
    assert abstain["sample_count"] == 3
    assert abstain["accepted_count"] == 2
    assert abstain["abstained_count"] == 1
    assert abstain["coverage"] == pytest.approx(2.0 / 3.0)
    assert abstain["overall_accuracy"] == pytest.approx(2.0 / 3.0)
    assert abstain["selective_accuracy"] == pytest.approx(1.0)
    assert abstain["selective_error"] == pytest.approx(0.0)
    assert abstain["mean_normalized_margin"] == pytest.approx((0.88 + 0.20 + 0.60) / 3.0)

    # Soft-target support and all-abstain edge case -> selective_accuracy/error are None.
    soft_t = np.array(
        [
            [0.9, 0.05, 0.025, 0.025],
            [0.1, 0.7, 0.1, 0.1],
            [0.8, 0.1, 0.05, 0.05],
            [np.nan, np.nan, np.nan, np.nan],
        ],
        dtype=np.float64,
    )
    all_abstain = evaluate_head_abstention(
        head,
        probs_4,
        soft_targets=soft_t,
        min_max_prob=0.95,
    )
    assert all_abstain["label_mode"] == "soft"
    assert all_abstain["accepted_count"] == 0
    assert all_abstain["abstained_count"] == 3
    assert all_abstain["coverage"] == pytest.approx(0.0)
    assert all_abstain["selective_accuracy"] is None
    assert all_abstain["selective_error"] is None

    # Fail-closed validation on bad distributions and thresholds.
    with pytest.raises(ValueError):
        normalized_choice_margin(np.array([0.6, 0.6]))
    with pytest.raises(ValueError):
        normalized_choice_margin(np.array([1.0]))
    with pytest.raises(ValueError):
        evaluate_head_abstention(head, probs_4, hard_labels=hard_y, min_margin=1.2)
    with pytest.raises(ValueError):
        evaluate_head_abstention(head, probs_4, hard_labels=hard_y, min_max_prob=True)
    with pytest.raises(ValueError):
        evaluate_head_abstention(head, probs_4)
