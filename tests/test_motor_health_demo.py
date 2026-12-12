"""Demo Task #2 portability tests: non-rover 1D telemetry through unmodified C11 runtime."""

import ctypes
import json
import math
import shutil
from pathlib import Path

import numpy as np
import pytest

from export.harness_export import quantize_student, run_quantized_reference
from interface import native_verify
from interface.native_verify import (
    ROOT,
    SOURCES,
    CAnswer,
    CNNModelDesc,
    CNNTrunkFn,
    CNNWorkspace,
)
from train import TrainConfig, load_checkpoint, resolve_architecture
from train.motor_health_demo import (
    MOTOR_CATALOGUE_VERSION,
    MOTOR_WEIGHT_BUDGET_BYTES,
    TELEMETRY_CHANNELS,
    generate_motor_health_dataset,
    main,
    motor_health_student_spec,
    motor_health_task_spec,
    train_and_export_motor_health_demo,
)

MC_NN_OK = 0
MC_V0_ERROR_LENGTH = 2
ANSWER_TYPE_MAP = {"noul": 1, "choice": 2, "score": 3}


def _compile_exported_model(build_dir: Path, weights_dir: Path, model_name: str):
    """Compile exported `<model>_weights.c` with unmodified firmware C11 sources."""
    so_path = build_dir / f"lib{model_name}.so"
    cmd = [
        "cc",
        "-std=c11",
        "-O2",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-pedantic",
        "-Wshadow",
        "-shared",
        "-fPIC",
        "-I",
        str(ROOT / "firmware/include"),
        "-I",
        str(weights_dir),
        *(str(src) for src in SOURCES),
        str(weights_dir / f"{model_name}_weights.c"),
        "-o",
        str(so_path),
        "-lm",
    ]
    native_verify.run_command(cmd)
    lib = native_verify.bind_native(so_path)
    desc = CNNModelDesc.in_dll(lib, f"{model_name}_model_desc")
    return lib, desc


def test_motor_health_spec_and_synthetic_dataset():
    task = motor_health_task_spec()
    student = motor_health_student_spec(model_version=1)
    resolved = resolve_architecture(task, student)

    assert task.input_shape == (16,)
    assert task.aux_dim == 0
    assert task.input_count == len(TELEMETRY_CHANNELS) == 16
    assert task.catalogue_version == MOTOR_CATALOGUE_VERSION == 2
    assert tuple(h.question_id for h in task.heads) == (10, 11, 12, 13)
    assert tuple(h.answer_type for h in task.heads) == ("noul", "choice", "score", "choice")
    assert tuple(h.option_count for h in task.heads) == (2, 3, 5, 4)

    assert student.trunk_type == "mlp"
    assert resolved.spatial_layer_count == 0
    assert resolved.feature_count == 24
    assert resolved.required_arena_bytes == 64

    ds_a = generate_motor_health_dataset(num_units=30, samples_per_unit=12, seed=20261212)
    ds_b = generate_motor_health_dataset(num_units=30, samples_per_unit=12, seed=20261212)
    assert ds_a.inputs.shape == (360, 16)
    assert ds_a.inputs.dtype == np.float32
    assert np.isfinite(ds_a.inputs).all()
    np.testing.assert_array_equal(ds_a.inputs, ds_b.inputs)
    for head in task.heads:
        labels = ds_a.hard_labels[head.name]
        assert set(np.unique(labels).tolist()) == set(range(head.option_count))


def test_motor_health_end_to_end_zero_runtime_edit_c11_parity(tmp_path):
    if shutil.which("cc") is None:
        pytest.skip("host C compiler unavailable")

    dataset = generate_motor_health_dataset(
        num_units=90, samples_per_unit=20, seed=20261212
    )
    out_dir = tmp_path / "motor_demo"
    summary = train_and_export_motor_health_demo(
        out_dir,
        dataset=dataset,
        model_name="motor_health_v1",
        model_version=1,
        train_config=TrainConfig(epochs=35, batch_size=64, lr=1e-2, seed=20261212),
        split_seed=20261212,
        eval_golden_count=16,
    )

    # Exact footprint and static opset-13 QDQ ONNX trunk checks
    mem = summary["export_manifest"]["memory"]
    assert mem["weight_bytes"] == 3156
    assert mem["weight_bytes"] < MOTOR_WEIGHT_BUDGET_BYTES
    assert mem["required_arena_bytes"] == 64
    assert all(v is False for v in summary["qualification_flags"].values())

    int8_graph = summary["export_manifest"]["onnx"]["int8_graph"]
    assert int8_graph["opsets"] == {"": 13}
    assert int8_graph["shapes"]["input"] == [1, 16]
    assert int8_graph["shapes"]["output"] == [1, 24]

    val_metrics = summary["train_metrics"]["val_post_calibration"]
    test_metrics = summary["train_metrics"]["test_post_calibration"]
    assert val_metrics["mean_accuracy"] >= 0.88
    assert test_metrics["mean_accuracy"] >= 0.88
    assert test_metrics["heads"]["fault_present"]["accuracy"] >= 0.95

    golden = json.loads(
        (out_dir / "export" / "motor_health_v1_golden.json").read_text(encoding="utf-8")
    )
    assert golden["catalogue_version"] == 2
    assert len(golden["samples"]) == 16
    assert all(sample["wire_frame_hex"] is None for sample in golden["samples"])

    # Compile generated weights with unmodified C11 firmware sources
    lib, c_desc = _compile_exported_model(tmp_path, out_dir / "export", "motor_health_v1")
    assert lib.mc_nn_validate_model(ctypes.byref(c_desc)) == MC_NN_OK
    assert c_desc.catalogue_version == 2
    assert c_desc.spatial_layer_count == 0
    assert c_desc.aux_count == 0
    assert c_desc.layer_count == 2
    assert c_desc.head_count == 4
    assert c_desc.input_count == 16
    assert c_desc.feature_count == 24
    assert c_desc.required_arena_bytes == 64

    folded_model, _ = load_checkpoint(out_dir / "train" / "checkpoint.pt", folded=True)
    cal_x = np.load(out_dir / "train" / "calibration_inputs.npy")
    qmodel = quantize_student(folded_model, cal_x)
    eval_x = np.asarray([s["input"] for s in golden["samples"]], dtype=np.float32)
    py_ref = run_quantized_reference(qmodel, eval_x)

    arena = np.zeros((c_desc.required_arena_bytes,), dtype=np.int8)
    features = np.zeros((c_desc.feature_count,), dtype=np.float32)
    ws = CNNWorkspace(
        arena=arena.ctypes.data_as(ctypes.POINTER(ctypes.c_int8)),
        arena_bytes=c_desc.required_arena_bytes,
        features=features.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
        feature_cap=c_desc.feature_count,
    )
    answers = (CAnswer * 4)()
    null_trunk = CNNTrunkFn()

    half = c_desc.required_arena_bytes // 2
    final_off = half if (c_desc.layer_count & 1) else 0
    first_sample_bytes = b""

    for idx in range(eval_x.shape[0]):
        row = np.ascontiguousarray(eval_x[idx], dtype=np.float32)
        arena.fill(0)
        features.fill(0.0)
        rc = lib.mc_nn_infer(
            ctypes.byref(c_desc),
            null_trunk,
            None,
            row.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            c_desc.input_count,
            ctypes.byref(ws),
            answers,
            4,
        )
        assert rc == MC_NN_OK
        if idx == 0:
            first_sample_bytes = bytes(answers)

        # 0-LSB INT8 trunk output parity
        c_final_i8 = arena[final_off : final_off + c_desc.feature_count]
        np.testing.assert_array_equal(c_final_i8, py_ref["final_trunk_i8"][idx])
        np.testing.assert_array_equal(
            c_final_i8,
            np.asarray(golden["samples"][idx]["quant_final_trunk_i8"], dtype=np.int8),
        )
        np.testing.assert_allclose(features, py_ref["features"][idx], rtol=0.0, atol=1e-6)

        for h_idx, head in enumerate(qmodel.heads):
            ans = answers[h_idx]
            assert ans.question_id == head.question_id
            assert ans.answer_type == ANSWER_TYPE_MAP[head.answer_type]
            assert ans.option_count == head.option_count
            assert ans.selected == int(py_ref["selected"][head.name][idx])
            c_probs = np.array(
                [ans.probabilities[k] for k in range(head.option_count)], dtype=np.float32
            )
            np.testing.assert_allclose(
                c_probs, py_ref["probabilities"][head.name][idx], rtol=0.0, atol=1e-6
            )
            assert math.isclose(
                float(ans.confidence),
                float(py_ref["confidence"][head.name][idx]),
                rel_tol=0.0,
                abs_tol=1e-6,
            )
            if head.answer_type == "noul":
                assert float(ans.confidence) == -1.0

    # Verify custom mc_nn_trunk_fn NPU swap-in hook works with arena=NULL and matches CPU heads
    npu_calls = 0
    ref_feat0 = np.ascontiguousarray(py_ref["features"][0], dtype=np.float32)

    @CNNTrunkFn
    def fake_npu_trunk(_ctx, _in, _in_cnt, _ws, feat_out, feat_cap):
        nonlocal npu_calls
        npu_calls += 1
        if feat_cap < c_desc.feature_count:
            return MC_V0_ERROR_LENGTH
        for i in range(c_desc.feature_count):
            feat_out[i] = float(ref_feat0[i])
        return MC_NN_OK

    npu_features = np.zeros((c_desc.feature_count,), dtype=np.float32)
    npu_ws = CNNWorkspace(
        arena=ctypes.POINTER(ctypes.c_int8)(),
        arena_bytes=0,
        features=npu_features.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
        feature_cap=c_desc.feature_count,
    )
    npu_answers = (CAnswer * 4)()
    row0 = np.ascontiguousarray(eval_x[0], dtype=np.float32)
    assert (
        lib.mc_nn_infer(
            ctypes.byref(c_desc),
            fake_npu_trunk,
            None,
            row0.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            c_desc.input_count,
            ctypes.byref(npu_ws),
            npu_answers,
            4,
        )
        == MC_NN_OK
    )
    assert npu_calls == 1
    assert bytes(npu_answers) == first_sample_bytes


def test_motor_health_cli_smoke(tmp_path, capsys):
    cli_out = tmp_path / "cli_run"
    rc = main(
        [
            "--output",
            str(cli_out),
            "--num-units",
            "30",
            "--samples-per-unit",
            "10",
            "--epochs",
            "4",
            "--seed",
            "20261212",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "motor_health_v1" in out
    assert "weights=3156 B" in out
    assert "arena=64 B" in out
    assert (cli_out / "motor_health_demo_summary.json").is_file()
