"""Unit tests for Slice 2: dual INT8 C11 weight bundle + static opset-13 QDQ ONNX export."""

import json

import numpy as np
import onnx
import pytest

from export.harness_export import (
    ABI_VERSION,
    HARNESS_GOLDEN_SCHEMA,
    TRAINED_TRUNK_SCHEMA,
    asymmetric_qparams,
    export_student_bundle,
    quantize_student,
    render_c11_weights,
    run_quantized_reference,
)
from interface.protocol import decode_decision
from train import (
    ConvLayerSpec,
    DatasetSplit,
    HeadSpec,
    LinearLayerSpec,
    PoolLayerSpec,
    StudentSpec,
    TaskSpec,
    TrainConfig,
    make_split_manifest,
    save_training_artifacts,
    train_student,
)


def _three_heads() -> tuple[HeadSpec, ...]:
    return (
        HeadSpec(1, "path_blocked", "noul", ("false", "true")),
        HeadSpec(2, "clear_sector", "choice", ("left", "centre", "right", "none")),
        HeadSpec(3, "speed_tier", "score", ("0", "1", "2", "3")),
    )


def _four_heads_v0() -> tuple[HeadSpec, ...]:
    return (
        *_three_heads(),
        HeadSpec(4, "mode", "choice", ("explore", "approach", "avoid", "dock", "halt")),
    )


def test_asymmetric_qparams_and_zero_representability():
    # Signed range includes exact 0.0 -> zero_point maps 0.0 cleanly
    s, zp = asymmetric_qparams(-2.0, 3.0, relu=False)
    assert s > 0.0
    assert -128 <= zp <= 127
    assert int(np.clip(np.rint(0.0 / s) + zp, -128, 127)) == zp

    # ReLU range uses full [-128, 127] with zero_point == -128
    s_relu, zp_relu = asymmetric_qparams(-1.5, 4.0, relu=True)
    assert s_relu > 0.0
    assert zp_relu == -128

    # Constant zero range floors cleanly without division by zero
    s_zero, zp_zero = asymmetric_qparams(0.0, 0.0, relu=True)
    assert s_zero > 0.0
    assert zp_zero == -128


def test_mlp_checkpoint_dual_export_parity_and_wire_golden(tmp_path):
    rng = np.random.default_rng(20261211)
    n_total = 320
    x = rng.normal(0.0, 1.0, size=(n_total, 8)).astype(np.float32)

    blocked = (x[:, 0] + 0.7 * x[:, 1] > 0.0).astype(np.int64)
    sector = np.where(
        blocked == 1,
        3,
        np.where(x[:, 2] > 0.4, 0, np.where(x[:, 2] < -0.4, 2, 1)),
    ).astype(np.int64)
    tier = np.digitize(x[:, 3] - 0.5 * x[:, 0], bins=[-0.6, 0.0, 0.6]).astype(np.int64)
    mode = np.where(blocked == 1, 2, np.where(tier >= 2, 1, 0)).astype(np.int64)

    manifest = make_split_manifest([f"m{i:04d}" for i in range(n_total)], seed=7)

    def make_split(split_name: str) -> DatasetSplit:
        idxs = manifest["splits"][split_name]["indices"]
        return DatasetSplit(
            inputs=x[idxs],
            hard_labels={
                "path_blocked": blocked[idxs],
                "clear_sector": sector[idxs],
                "speed_tier": tier[idxs],
                "mode": mode[idxs],
            },
        )

    # Use catalogue_version=0 (4-head v0 wire contract) so wire_frame_hex is emitted and decoded
    task = TaskSpec("mlp_v0_wire", (8,), _four_heads_v0(), catalogue_version=0)
    student = StudentSpec.mlp((32, 16), batch_norm=True, model_version=2)
    train_res = train_student(
        task,
        student,
        make_split("train"),
        make_split("val"),
        make_split("test"),
        config=TrainConfig(epochs=35, batch_size=32, lr=1.5e-2, seed=7),
        split_manifest=manifest,
    )
    ckpt_dir = tmp_path / "train_out"
    save_training_artifacts(train_res, ckpt_dir)

    cal_x = x[manifest["splits"]["train"]["indices"]]
    eval_x = x[manifest["splits"]["test"]["indices"][:16]]
    exp_dir = tmp_path / "export_mlp"

    exp_manifest = export_student_bundle(
        ckpt_dir / "checkpoint.pt",
        "demo_mlp",
        exp_dir,
        calibration_inputs=cal_x,
        evaluation_inputs=eval_x,
    )

    assert exp_manifest["schema"] == TRAINED_TRUNK_SCHEMA
    assert exp_manifest["untrained"] is False
    assert exp_manifest["abi_version"] == ABI_VERSION
    assert exp_manifest["model_version"] == 2
    assert all(v is False for v in exp_manifest["qualification_flags"].values())

    expected_files = {
        "demo_mlp_weights.h",
        "demo_mlp_weights.c",
        "demo_mlp_trunk_float.onnx",
        "demo_mlp_trunk_int8.prepared.onnx",
        "demo_mlp_trunk_int8.onnx",
        "demo_mlp_golden.json",
    }
    assert set(exp_manifest["artifacts"]) == expected_files
    for fname in expected_files:
        assert (exp_dir / fname).is_file()

    # Verify ONNX static opset-13 QDQ graph
    int8_graph = exp_manifest["onnx"]["int8_graph"]
    assert int8_graph["opsets"] == {"": 13}
    assert int8_graph["shapes"]["input"] == [1, 8]
    assert int8_graph["shapes"]["output"] == [1, 16]
    assert {"QuantizeLinear", "DequantizeLinear"}.issubset(int8_graph["operators"])
    onnx.checker.check_model(onnx.load(exp_dir / "demo_mlp_trunk_int8.onnx"), full_check=True)

    # Verify parity between float PyTorch, ORT float, ORT INT8 QDQ, and C11 INT8 reference
    golden = json.loads((exp_dir / "demo_mlp_golden.json").read_text(encoding="utf-8"))
    float_feats = np.asarray([s["float_features"] for s in golden["samples"]], dtype=np.float64)
    feat_rms = max(float(np.sqrt(np.mean(float_feats**2))), 1e-6)
    c11_rmse = exp_manifest["parity"]["float_vs_c11_int8_features"]["rmse"]
    ort_qdq_rmse = exp_manifest["parity"]["float_vs_ort_qdq_features"]["rmse"]
    assert exp_manifest["parity"]["float_vs_ort_float_features"]["max_abs_error"] < 1e-5
    assert c11_rmse < 0.15 and c11_rmse / feat_rms < 0.08
    assert ort_qdq_rmse < 0.15 and ort_qdq_rmse / feat_rms < 0.08
    for head_name, h_info in exp_manifest["parity"]["heads"].items():
        assert h_info["argmax_agreement"] >= 0.90, f"low agreement on {head_name}"
        assert h_info["probability_error"]["mean_abs_error"] < 0.05

    # Verify generated C11 header/source symbols & structure
    header_txt = (exp_dir / "demo_mlp_weights.h").read_text(encoding="utf-8")
    source_txt = (exp_dir / "demo_mlp_weights.c").read_text(encoding="utf-8")
    assert "extern const mc_nn_model_desc demo_mlp_model_desc;" in header_txt
    assert "MC_MODEL_DEMO_MLP_WEIGHTS_H" in header_txt
    assert ".abi_version = MC_NN_ABI_VERSION," in source_txt
    assert ".op = MC_NN_OP_LINEAR," in source_txt
    assert ".answer_type = MC_V0_TYPE_NOUL," in source_txt
    assert ".answer_type = MC_V0_TYPE_CHOICE," in source_txt
    assert ".answer_type = MC_V0_TYPE_SCORE," in source_txt

    # Verify golden JSON schema and valid protocol v0 CRC32 wire frame decoding
    assert golden["schema"] == HARNESS_GOLDEN_SCHEMA
    assert len(golden["samples"]) == 16
    for sample in golden["samples"]:
        assert sample["wire_frame_hex"] is not None
        decoded = decode_decision(bytes.fromhex(sample["wire_frame_hex"]))
        assert decoded.model_version == 2
        assert decoded.catalogue_version == 0
        assert len(decoded.answers) == 4


def test_conv2d_mlp_dual_branch_and_depthwise_export_parity(tmp_path):
    rng = np.random.default_rng(20261213)
    n_total = 280
    grid = rng.normal(0.0, 0.3, size=(n_total, 2, 8, 8)).astype(np.float32)
    aux = rng.normal(0.0, 1.0, size=(n_total, 4)).astype(np.float32)

    center_obs = rng.integers(0, 2, size=n_total)
    left_obs = rng.integers(0, 2, size=n_total)
    for i in range(n_total):
        if center_obs[i]:
            grid[i, 0, 2:6, 3:5] += 2.2
        if left_obs[i]:
            grid[i, 0, 2:6, 0:2] += 2.2

    flat_x = np.concatenate((grid.reshape(n_total, -1), aux), axis=1)
    sector = np.where(center_obs == 0, 1, np.where(left_obs == 0, 0, 2)).astype(np.int64)
    tier = np.where(center_obs == 1, 0, np.where(aux[:, 0] > 0.0, 3, 1)).astype(np.int64)

    manifest = make_split_manifest([f"c{i:04d}" for i in range(n_total)], seed=13)

    def make_split(split_name: str) -> DatasetSplit:
        idxs = manifest["splits"][split_name]["indices"]
        return DatasetSplit(
            inputs=flat_x[idxs],
            hard_labels={
                "path_blocked": center_obs[idxs],
                "clear_sector": sector[idxs],
                "speed_tier": tier[idxs],
            },
        )

    task = TaskSpec("rover_conv_demo", (2, 8, 8), _three_heads(), aux_dim=4)
    student = StudentSpec.conv2d_mlp(
        spatial_layers=(
            ConvLayerSpec(8, (3, 3), (1, 1), (1, 1), batch_norm=True),
            ConvLayerSpec(8, (3, 3), (2, 2), (1, 1), groups=8, batch_norm=True),
            PoolLayerSpec(kernel_size=(2, 2), stride=(2, 2)),
            ConvLayerSpec(12, (1, 1), (1, 1), (0, 0), batch_norm=True),
            PoolLayerSpec(global_pool=True),
        ),
        linear_layers=(LinearLayerSpec(16, activation="relu", batch_norm=True),),
        has_aux=True,
        model_version=1,
    )
    train_res = train_student(
        task,
        student,
        make_split("train"),
        make_split("val"),
        make_split("test"),
        config=TrainConfig(epochs=30, batch_size=32, lr=1.5e-2, seed=13),
        split_manifest=manifest,
    )

    cal_x = flat_x[manifest["splits"]["train"]["indices"]]
    eval_x = flat_x[manifest["splits"]["test"]["indices"][:12]]
    exp_dir = tmp_path / "export_conv_mlp"

    exp_manifest = export_student_bundle(
        train_res.folded_model,
        "rover_tiny",
        exp_dir,
        calibration_inputs=cal_x,
        evaluation_inputs=eval_x,
    )

    conv_golden = json.loads((exp_dir / "rover_tiny_golden.json").read_text(encoding="utf-8"))
    conv_feats = np.asarray(
        [s["float_features"] for s in conv_golden["samples"]], dtype=np.float64
    )
    conv_rms = max(float(np.sqrt(np.mean(conv_feats**2))), 1e-6)
    conv_c11_rmse = exp_manifest["parity"]["float_vs_c11_int8_features"]["rmse"]
    conv_ort_rmse = exp_manifest["parity"]["float_vs_ort_qdq_features"]["rmse"]

    assert exp_manifest["memory"]["weight_bytes"] < 32 * 1024
    assert exp_manifest["memory"]["required_arena_bytes"] <= 2 * 4096
    assert exp_manifest["onnx"]["int8_graph"]["shapes"]["input"] == [1, 132]
    assert exp_manifest["onnx"]["int8_graph"]["shapes"]["output"] == [1, 16]
    assert exp_manifest["parity"]["float_vs_ort_float_features"]["max_abs_error"] < 1e-5
    assert conv_c11_rmse < 0.15 and conv_c11_rmse / conv_rms < 0.08
    assert conv_ort_rmse < 0.15 and conv_ort_rmse / conv_rms < 0.08
    for head_name, h_info in exp_manifest["parity"]["heads"].items():
        assert h_info["argmax_agreement"] >= 0.90, f"low agreement on {head_name}"
        assert h_info["probability_error"]["mean_abs_error"] < 0.05

    # Verify 3-question student on catalogue_version=1 emits 100-byte CRC32 wire frames
    for sample in conv_golden["samples"]:
        assert sample["wire_frame_hex"] is not None
        wire = bytes.fromhex(sample["wire_frame_hex"])
        assert len(wire) == 100
        decoded = decode_decision(wire)
        assert decoded.catalogue_version == 1
        assert decoded.model_version == 1
        assert len(decoded.answers) == 3

    # Check concat-domain consistency in QuantizedModel directly
    qmodel = quantize_student(train_res.folded_model, cal_x)
    sp_last = qmodel.layers[qmodel.spatial_layer_count - 1]
    lin_first = qmodel.layers[qmodel.spatial_layer_count]
    assert qmodel.aux_scale == sp_last.out_scale == lin_first.in_scale
    assert qmodel.aux_zero_point == sp_last.out_zero_point == lin_first.in_zero_point

    # Direct-concat conv2d_mlp (no post-fusion linear layers) and pure conv2d (4D ONNX input)
    direct_student = StudentSpec.conv2d_mlp(
        spatial_layers=(
            ConvLayerSpec(8, (3, 3), (2, 2), (1, 1)),
            PoolLayerSpec(global_pool=True),
        ),
        linear_layers=(),
        has_aux=True,
    )
    direct_res = train_student(
        task,
        direct_student,
        make_split("train"),
        make_split("val"),
        config=TrainConfig(epochs=4, batch_size=32, lr=1e-2, seed=19),
    )
    q_direct = quantize_student(direct_res.folded_model, cal_x)
    assert q_direct.aux_scale == 0.0
    assert q_direct.spatial_layer_count == q_direct.layer_count
    direct_ref = run_quantized_reference(q_direct, eval_x[:4])
    assert direct_ref["features"].shape == (4, 12)  # 8 spatial + 4 float aux

    pure_task = TaskSpec("pure_conv_2d", (2, 8, 8), _three_heads(), aux_dim=0)
    pure_student = StudentSpec.conv2d_mlp(
        spatial_layers=(
            ConvLayerSpec(8, (3, 3), (2, 2), (1, 1)),
            PoolLayerSpec(global_pool=True),
        ),
        linear_layers=(),
        has_aux=False,
    )
    pure_split = DatasetSplit(
        inputs=grid[:64].reshape(64, -1),
        hard_labels={
            "path_blocked": center_obs[:64],
            "clear_sector": sector[:64],
            "speed_tier": tier[:64],
        },
    )
    pure_res = train_student(
        pure_task,
        pure_student,
        pure_split,
        pure_split,
        config=TrainConfig(epochs=3, batch_size=32, lr=1e-2, seed=23),
    )
    pure_manifest = export_student_bundle(
        pure_res.folded_model,
        "pure_tof",
        tmp_path / "export_pure_conv",
        calibration_inputs=grid[:16].reshape(16, -1),
        evaluation_inputs=grid[16:20].reshape(4, -1),
    )
    assert pure_manifest["onnx"]["int8_graph"]["shapes"]["input"] == [1, 2, 8, 8]
    assert pure_manifest["onnx"]["int8_graph"]["shapes"]["output"] == [1, 8]


def test_export_rejects_unsafe_name_and_nonempty_output(tmp_path):
    task = TaskSpec("bad_guard", (4,), _three_heads())
    student = StudentSpec.mlp((8,))
    split = DatasetSplit(
        inputs=np.ones((12, 4), dtype=np.float32),
        hard_labels={
            "path_blocked": np.zeros(12, dtype=np.int64),
            "clear_sector": np.ones(12, dtype=np.int64),
            "speed_tier": np.zeros(12, dtype=np.int64),
        },
    )
    res = train_student(
        task, student, split, split, config=TrainConfig(epochs=2, batch_size=6, seed=1)
    )
    qmodel = quantize_student(res.folded_model, split.inputs)

    with pytest.raises(ValueError, match="model_name"):
        render_c11_weights(qmodel, "Bad-Name!")

    nonempty = tmp_path / "existing"
    nonempty.mkdir()
    (nonempty / "marker.txt").write_text("x", encoding="utf-8")
    with pytest.raises(FileExistsError):
        export_student_bundle(
            res.folded_model,
            "ok_name",
            nonempty,
            calibration_inputs=split.inputs,
            evaluation_inputs=split.inputs[:2],
        )
