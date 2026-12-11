"""End-to-end Slice 1 -> Slice 2 -> Slice 3 C11 neural trunk parity & guard tests."""

import ctypes
import json
import math
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from export.harness_export import (
    export_student_bundle,
    quantize_student,
    render_c11_weights,
    run_quantized_reference,
)
from interface import native_verify
from interface.native_verify import (
    ROOT,
    SOURCES,
    CAnswer,
    CDecision,
    CNNHeadDesc,
    CNNLayerDesc,
    CNNModelDesc,
    CNNTrunkFn,
    CNNWorkspace,
    build_native,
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
    train_student,
)

MC_NN_OK = 0
MC_V0_ERROR_ARGUMENT = 1
MC_V0_ERROR_LENGTH = 2
MC_V0_ERROR_DECISION = 6

OP_MAP = {"conv2d": 1, "avgpool2d": 2, "linear": 3}
ACT_MAP = {"none": 0, "relu": 1}
ANSWER_TYPE_MAP = {"noul": 1, "choice": 2, "score": 3}


@pytest.fixture(scope="module")
def native_lib(tmp_path_factory):
    if shutil.which("cc") is None:
        pytest.skip("host C compiler unavailable")
    lib, _ = build_native(tmp_path_factory.mktemp("nn_native"), optimization="-O2")
    return lib


def _keep_c_model(qmodel):
    """Build ctypes CNNModelDesc from QuantizedModel and retain backing buffers."""
    keep: list[object] = []

    def as_ptr(arr: np.ndarray | None, ctype):
        if arr is None:
            return ctypes.POINTER(ctype)()
        buf = np.ascontiguousarray(arr)
        keep.append(buf)
        return buf.ctypes.data_as(ctypes.POINTER(ctype))

    c_layers = (CNNLayerDesc * qmodel.layer_count)()
    for idx, layer in enumerate(qmodel.layers):
        c_layers[idx] = CNNLayerDesc(
            op=OP_MAP[layer.op],
            activation=ACT_MAP[layer.activation],
            in_c=layer.in_c,
            in_h=layer.in_h,
            in_w=layer.in_w,
            out_c=layer.out_c,
            out_h=layer.out_h,
            out_w=layer.out_w,
            k_h=layer.k_h,
            k_w=layer.k_w,
            stride_h=layer.stride_h,
            stride_w=layer.stride_w,
            pad_h=layer.pad_h,
            pad_w=layer.pad_w,
            groups=layer.groups,
            in_zero_point=layer.in_zero_point,
            out_zero_point=layer.out_zero_point,
            in_scale=layer.in_scale,
            out_scale=layer.out_scale,
            weights=as_ptr(layer.weights, ctypes.c_int8),
            weight_count=layer.weights.size if layer.weights is not None else 0,
            biases=as_ptr(layer.biases, ctypes.c_int32),
            bias_count=layer.biases.size if layer.biases is not None else 0,
            out_multipliers=as_ptr(layer.out_multipliers, ctypes.c_float),
            multiplier_count=layer.out_multipliers.size
            if layer.out_multipliers is not None
            else 0,
        )
    keep.append(c_layers)

    c_heads = (CNNHeadDesc * qmodel.head_count)()
    for idx, head in enumerate(qmodel.heads):
        c_heads[idx] = CNNHeadDesc(
            question_id=head.question_id,
            answer_type=ANSWER_TYPE_MAP[head.answer_type],
            option_count=head.option_count,
            _pad=0,
            weights=as_ptr(head.weights, ctypes.c_float),
            weight_count=head.weights.size,
            biases=as_ptr(head.biases, ctypes.c_float),
            bias_count=head.biases.size,
        )
    keep.append(c_heads)

    c_model = CNNModelDesc(
        abi_version=qmodel.abi_version,
        model_version=qmodel.model_version,
        catalogue_version=qmodel.catalogue_version,
        input_count=qmodel.input_count,
        grid_count=qmodel.grid_count,
        aux_count=qmodel.aux_count,
        feature_count=qmodel.feature_count,
        layer_count=qmodel.layer_count,
        spatial_layer_count=qmodel.spatial_layer_count,
        head_count=qmodel.head_count,
        input_zero_point=qmodel.input_zero_point,
        aux_zero_point=qmodel.aux_zero_point,
        feature_zero_point=qmodel.feature_zero_point,
        _pad=0,
        input_scale=qmodel.input_scale,
        aux_scale=qmodel.aux_scale,
        feature_scale=qmodel.feature_scale,
        input_mean=as_ptr(qmodel.input_mean, ctypes.c_float),
        input_inv_std=as_ptr(qmodel.input_inv_std, ctypes.c_float),
        layers=c_layers,
        heads=c_heads,
        required_arena_bytes=qmodel.required_arena_bytes,
    )
    keep.append(c_model)
    return c_model, keep


def _assert_c11_matches_python_exact(lib, qmodel, eval_x: np.ndarray) -> None:
    """Assert 0-LSB INT8 trunk parity and <= 1e-6 feature/probability/confidence parity."""
    c_model, _keep = _keep_c_model(qmodel)
    assert lib.mc_nn_validate_model(ctypes.byref(c_model)) == MC_NN_OK

    py_ref = run_quantized_reference(qmodel, eval_x)

    arena = np.zeros((qmodel.required_arena_bytes,), dtype=np.int8)
    features = np.zeros((qmodel.feature_count,), dtype=np.float32)
    ws = CNNWorkspace(
        arena=arena.ctypes.data_as(ctypes.POINTER(ctypes.c_int8)),
        arena_bytes=qmodel.required_arena_bytes,
        features=features.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
        feature_cap=qmodel.feature_count,
    )
    answers = (CAnswer * qmodel.head_count)()
    null_trunk = CNNTrunkFn()

    half = qmodel.required_arena_bytes // 2
    final_offset = half if (qmodel.layer_count & 1) else 0
    final_q_len = py_ref["final_trunk_i8"].shape[1]

    for row_idx in range(eval_x.shape[0]):
        row = np.ascontiguousarray(eval_x[row_idx], dtype=np.float32)
        arena.fill(0)
        features.fill(0.0)
        rc = lib.mc_nn_infer(
            ctypes.byref(c_model),
            null_trunk,
            None,
            row.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            qmodel.input_count,
            ctypes.byref(ws),
            answers,
            qmodel.head_count,
        )
        assert rc == MC_NN_OK

        # 0-LSB bit-exact INT8 final trunk activation parity
        c_final_i8 = arena[final_offset : final_offset + final_q_len]
        np.testing.assert_array_equal(c_final_i8, py_ref["final_trunk_i8"][row_idx])

        # <= 1e-6 float feature parity
        np.testing.assert_allclose(
            features, py_ref["features"][row_idx], rtol=0.0, atol=1e-6
        )

        # Head probabilities, selections, and confidence parity
        for h_idx, head in enumerate(qmodel.heads):
            ans = answers[h_idx]
            assert ans.question_id == head.question_id
            assert ans.answer_type == ANSWER_TYPE_MAP[head.answer_type]
            assert ans.option_count == head.option_count
            assert ans.selected == int(py_ref["selected"][head.name][row_idx])
            c_probs = np.array(
                [ans.probabilities[k] for k in range(head.option_count)], dtype=np.float32
            )
            np.testing.assert_allclose(
                c_probs, py_ref["probabilities"][head.name][row_idx], rtol=0.0, atol=1e-6
            )
            assert math.isclose(
                float(ans.confidence),
                float(py_ref["confidence"][head.name][row_idx]),
                rel_tol=0.0,
                abs_tol=1e-6,
            )


def _compile_generated_weights_and_load(
    tmp_path: Path, model_name: str, weights_dir: Path
):
    """Compile Slice 2 generated `<model>_weights.c` with strict C11 flags and bind symbol."""
    so_path = tmp_path / f"lib{model_name}.so"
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


def _four_heads_v0() -> tuple[HeadSpec, ...]:
    return (
        HeadSpec(1, "path_blocked", "noul", ("false", "true")),
        HeadSpec(2, "clear_sector", "choice", ("left", "centre", "right", "none")),
        HeadSpec(3, "speed_tier", "score", ("0", "1", "2", "3")),
        HeadSpec(4, "mode", "choice", ("explore", "approach", "avoid", "dock", "halt")),
    )


def test_generated_c11_mlp_bundle_exact_parity_and_wire_bytes(tmp_path):
    if shutil.which("cc") is None:
        pytest.skip("host C compiler unavailable")

    rng = np.random.default_rng(20261214)
    n_total = 160
    x = rng.normal(0.0, 1.0, size=(n_total, 8)).astype(np.float32)
    blocked = (x[:, 0] + x[:, 1] > 0.0).astype(np.int64)
    sector = np.where(blocked == 1, 3, np.where(x[:, 2] > 0.0, 0, 2)).astype(np.int64)
    tier = np.digitize(x[:, 3], bins=[-0.5, 0.0, 0.5]).astype(np.int64)
    mode = np.where(blocked == 1, 2, 1).astype(np.int64)

    manifest = make_split_manifest([f"s{i:03d}" for i in range(n_total)], seed=31)
    tr = manifest["splits"]["train"]["indices"]
    va = manifest["splits"]["val"]["indices"]
    te = manifest["splits"]["test"]["indices"][:10]

    def split(idxs):
        return DatasetSplit(
            inputs=x[idxs],
            hard_labels={
                "path_blocked": blocked[idxs],
                "clear_sector": sector[idxs],
                "speed_tier": tier[idxs],
                "mode": mode[idxs],
            },
        )

    task = TaskSpec("mlp_c_parity", (8,), _four_heads_v0(), catalogue_version=0)
    student = StudentSpec.mlp((24, 16), batch_norm=True, model_version=3)
    res = train_student(
        task,
        student,
        split(tr),
        split(va),
        split(te),
        config=TrainConfig(epochs=20, batch_size=32, lr=1.5e-2, seed=31),
    )

    exp_dir = tmp_path / "exported"
    export_student_bundle(
        res.folded_model,
        "mlp_c11",
        exp_dir,
        calibration_inputs=x[tr],
        evaluation_inputs=x[te],
    )
    golden = json.loads((exp_dir / "mlp_c11_golden.json").read_text(encoding="utf-8"))

    # Compile Slice 2 generated mlp_c11_weights.c directly with firmware/micro_classifier_*.c
    lib, c_desc = _compile_generated_weights_and_load(tmp_path, "mlp_c11", exp_dir)
    assert lib.mc_nn_validate_model(ctypes.byref(c_desc)) == MC_NN_OK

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

    for sample in golden["samples"]:
        inp = np.ascontiguousarray(sample["input"], dtype=np.float32)
        rc = lib.mc_nn_infer(
            ctypes.byref(c_desc),
            null_trunk,
            None,
            inp.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            c_desc.input_count,
            ctypes.byref(ws),
            answers,
            4,
        )
        assert rc == MC_NN_OK
        np.testing.assert_array_equal(
            arena[final_off : final_off + c_desc.feature_count],
            np.asarray(sample["quant_final_trunk_i8"], dtype=np.int8),
        )
        np.testing.assert_allclose(
            features,
            np.asarray(sample["quant_features"], dtype=np.float32),
            rtol=0.0,
            atol=1e-6,
        )

        # Encode C11 decision frame and compare against Python golden CRC32 wire frame!
        dec = CDecision(
            sequence=sample["index"] + 1,
            timestamp_us=(sample["index"] + 1) * 50_000,
            latency_us=0,
            status=0,
            model_version=c_desc.model_version,
            catalogue_version=c_desc.catalogue_version,
            answer_mask=15,
        )
        for h_i in range(4):
            dec.answers[h_i] = answers[h_i]
        wire_buf = (ctypes.c_uint8 * 128)()
        written = ctypes.c_size_t(0)
        assert (
            lib.mc_v0_encode_decision(
                ctypes.byref(dec), wire_buf, 128, ctypes.byref(written)
            )
            == 0
        )
        assert written.value == 128
        c_wire = bytes(wire_buf[: written.value])
        py_wire = bytes.fromhex(sample["wire_frame_hex"])
        # Decoded packets match within <= 1e-6 on float probabilities/confidence, exact on ints
        c_dec = decode_decision(c_wire)
        py_dec = decode_decision(py_wire)
        assert (c_dec.sequence, c_dec.model_version, c_dec.catalogue_version) == (
            py_dec.sequence,
            py_dec.model_version,
            py_dec.catalogue_version,
        )
        for ca, pa in zip(c_dec.answers, py_dec.answers, strict=True):
            assert (ca.question_id, ca.selected) == (pa.question_id, pa.selected)
            np.testing.assert_allclose(ca.probabilities, pa.probabilities, rtol=0.0, atol=1e-6)


def test_conv2d_depthwise_avgpool_aux_and_generic_heads_exact_parity(native_lib, tmp_path):
    rng = np.random.default_rng(20261215)
    n = 96
    grid = rng.normal(0.0, 0.5, size=(n, 2, 8, 8)).astype(np.float32)
    aux = rng.normal(0.0, 1.0, size=(n, 4)).astype(np.float32)
    flat_x = np.concatenate((grid.reshape(n, -1), aux), axis=1)

    # Include a 3-option choice head (question_id=5) to exercise generic option_count=3 & qid>4
    generic_heads = (
        HeadSpec(1, "path_blocked", "noul", ("false", "true")),
        HeadSpec(2, "clear_sector", "choice", ("left", "centre", "right", "none")),
        HeadSpec(3, "speed_tier", "score", ("0", "1", "2", "3")),
        HeadSpec(5, "surface_class", "choice", ("tile", "carpet", "ramp")),
    )
    y_blk = rng.integers(0, 2, size=n, dtype=np.int64)
    y_sec = rng.integers(0, 4, size=n, dtype=np.int64)
    y_spd = rng.integers(0, 4, size=n, dtype=np.int64)
    y_srf = rng.integers(0, 3, size=n, dtype=np.int64)
    split = DatasetSplit(
        inputs=flat_x,
        hard_labels={
            "path_blocked": y_blk,
            "clear_sector": y_sec,
            "speed_tier": y_spd,
            "surface_class": y_srf,
        },
    )

    # 1. Dual-branch Conv2D + Depthwise Conv2D + AvgPool2D + quantized aux + Linear
    task = TaskSpec("conv_aux_parity", (2, 8, 8), generic_heads, aux_dim=4)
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
    )
    res = train_student(
        task, student, split, split, config=TrainConfig(epochs=6, batch_size=32, seed=55)
    )
    qmodel = quantize_student(res.folded_model, flat_x)
    _assert_c11_matches_python_exact(native_lib, qmodel, flat_x[:12])

    # Also prove generated C11 file for dual-branch depthwise model compiles cleanly under -Werror
    h_txt, c_txt = render_c11_weights(qmodel, "rover_dw")
    (tmp_path / "rover_dw_weights.h").write_text(h_txt, encoding="utf-8")
    (tmp_path / "rover_dw_weights.c").write_text(c_txt, encoding="utf-8")
    dw_lib, dw_desc = _compile_generated_weights_and_load(tmp_path, "rover_dw", tmp_path)
    assert dw_lib.mc_nn_validate_model(ctypes.byref(dw_desc)) == MC_NN_OK

    # 2. Direct-concat float aux mode (spatial_layer_count == layer_count)
    direct_student = StudentSpec.conv2d_mlp(
        spatial_layers=(
            ConvLayerSpec(6, (3, 3), (2, 2), (1, 1)),
            PoolLayerSpec(global_pool=True),
        ),
        linear_layers=(),
        has_aux=True,
    )
    direct_res = train_student(
        task,
        direct_student,
        split,
        split,
        config=TrainConfig(epochs=4, batch_size=32, seed=56, normalize_inputs=False),
    )
    q_direct = quantize_student(direct_res.folded_model, flat_x)
    _assert_c11_matches_python_exact(native_lib, q_direct, flat_x[:8])

    # 3. Pure 2D spatial conv without aux (aux_count == 0)
    pure_task = TaskSpec("pure_spatial", (2, 8, 8), generic_heads[:3], aux_dim=0)
    pure_student = StudentSpec.conv2d_mlp(
        spatial_layers=(
            ConvLayerSpec(8, (3, 1), (1, 1), (1, 0)),  # 1D-like temporal kernel
            ConvLayerSpec(8, (1, 3), (1, 1), (0, 1)),
            PoolLayerSpec(global_pool=True),
        ),
        linear_layers=(),
        has_aux=False,
    )
    pure_x = grid.reshape(n, -1)
    pure_split = DatasetSplit(
        inputs=pure_x,
        hard_labels={"path_blocked": y_blk, "clear_sector": y_sec, "speed_tier": y_spd},
    )
    pure_res = train_student(
        pure_task, pure_student, pure_split, pure_split, config=TrainConfig(epochs=4, seed=57)
    )
    q_pure = quantize_student(pure_res.folded_model, pure_x)
    _assert_c11_matches_python_exact(native_lib, q_pure, pure_x[:8])


def test_nn_npu_hook_and_negative_atomicity_guards(native_lib):
    rng = np.random.default_rng(20261216)
    x = rng.normal(0.0, 1.0, size=(32, 4)).astype(np.float32)
    task = TaskSpec("guards", (4,), _four_heads_v0(), catalogue_version=0)
    student = StudentSpec.mlp((8,))
    split = DatasetSplit(
        inputs=x,
        hard_labels={
            "path_blocked": rng.integers(0, 2, size=32),
            "clear_sector": rng.integers(0, 4, size=32),
            "speed_tier": rng.integers(0, 4, size=32),
            "mode": rng.integers(0, 5, size=32),
        },
    )
    res = train_student(task, student, split, split, config=TrainConfig(epochs=4, seed=61))
    qmodel = quantize_student(res.folded_model, x)
    c_model, _keep = _keep_c_model(qmodel)

    arena = np.zeros((qmodel.required_arena_bytes,), dtype=np.int8)
    features = np.zeros((qmodel.feature_count,), dtype=np.float32)
    ws = CNNWorkspace(
        arena=arena.ctypes.data_as(ctypes.POINTER(ctypes.c_int8)),
        arena_bytes=qmodel.required_arena_bytes,
        features=features.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
        feature_cap=qmodel.feature_count,
    )
    answers = (CAnswer * 4)()
    null_trunk = CNNTrunkFn()
    row0 = np.ascontiguousarray(x[0], dtype=np.float32)

    assert (
        native_lib.mc_nn_infer(
            ctypes.byref(c_model),
            null_trunk,
            None,
            row0.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            4,
            ctypes.byref(ws),
            answers,
            4,
        )
        == MC_NN_OK
    )
    baseline_bytes = bytes(answers)

    # Custom NPU swap-in hook returning synthetic features without touching CPU arena
    npu_calls = 0
    npu_feat = np.linspace(-0.5, 0.5, qmodel.feature_count, dtype=np.float32)

    @CNNTrunkFn
    def fake_npu_ok(_ctx, _in, _in_cnt, _ws, feat_out, feat_cap):
        nonlocal npu_calls
        npu_calls += 1
        if feat_cap < qmodel.feature_count:
            return MC_V0_ERROR_LENGTH
        for i in range(qmodel.feature_count):
            feat_out[i] = float(npu_feat[i])
        return MC_NN_OK

    npu_ws = CNNWorkspace(
        arena=ctypes.POINTER(ctypes.c_int8)(),
        arena_bytes=0,
        features=features.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
        feature_cap=qmodel.feature_count,
    )
    npu_answers = (CAnswer * 4)()
    assert (
        native_lib.mc_nn_infer(
            ctypes.byref(c_model),
            fake_npu_ok,
            None,
            row0.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            4,
            ctypes.byref(npu_ws),
            npu_answers,
            4,
        )
        == MC_NN_OK
    )
    assert npu_calls == 1
    np.testing.assert_allclose(features, npu_feat, rtol=0.0, atol=0.0)

    # Atomicity helper: answers must remain byte-for-byte identical on every failure
    # 1. NULL model
    assert native_lib.mc_nn_validate_model(None) == MC_V0_ERROR_ARGUMENT
    assert (
        native_lib.mc_nn_infer(
            None,
            null_trunk,
            None,
            row0.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            4,
            ctypes.byref(ws),
            answers,
            4,
        )
        == MC_V0_ERROR_ARGUMENT
    )
    assert bytes(answers) == baseline_bytes

    # 2. Bad ABI version
    c_model.abi_version = 99
    assert native_lib.mc_nn_validate_model(ctypes.byref(c_model)) == MC_V0_ERROR_ARGUMENT
    assert (
        native_lib.mc_nn_infer(
            ctypes.byref(c_model),
            null_trunk,
            None,
            row0.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            4,
            ctypes.byref(ws),
            answers,
            4,
        )
        == MC_V0_ERROR_ARGUMENT
    )
    assert bytes(answers) == baseline_bytes
    c_model.abi_version = 1

    # 3. Short arena
    ws.arena_bytes = qmodel.required_arena_bytes - 2
    assert (
        native_lib.mc_nn_infer(
            ctypes.byref(c_model),
            null_trunk,
            None,
            row0.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            4,
            ctypes.byref(ws),
            answers,
            4,
        )
        == MC_V0_ERROR_LENGTH
    )
    assert bytes(answers) == baseline_bytes
    ws.arena_bytes = qmodel.required_arena_bytes

    # 4. Short answer_cap
    assert (
        native_lib.mc_nn_infer(
            ctypes.byref(c_model),
            null_trunk,
            None,
            row0.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            4,
            ctypes.byref(ws),
            answers,
            3,
        )
        == MC_V0_ERROR_LENGTH
    )
    assert bytes(answers) == baseline_bytes

    # 5. NaN input
    nan_row = row0.copy()
    nan_row[1] = np.float32("nan")
    assert (
        native_lib.mc_nn_infer(
            ctypes.byref(c_model),
            null_trunk,
            None,
            nan_row.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            4,
            ctypes.byref(ws),
            answers,
            4,
        )
        == MC_V0_ERROR_DECISION
    )
    assert bytes(answers) == baseline_bytes

    # 6. Custom NPU hook writing NaN features
    @CNNTrunkFn
    def fake_npu_nan(_ctx, _in, _in_cnt, _ws, feat_out, _feat_cap):
        feat_out[0] = float("nan")
        return MC_NN_OK

    assert (
        native_lib.mc_nn_infer(
            ctypes.byref(c_model),
            fake_npu_nan,
            None,
            row0.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            4,
            ctypes.byref(npu_ws),
            answers,
            4,
        )
        == MC_V0_ERROR_DECISION
    )
    assert bytes(answers) == baseline_bytes


@pytest.mark.parametrize("flag", ["-ffast-math", "-ffinite-math-only"])
def test_nn_c_rejects_unsafe_math_flags(tmp_path, flag):
    if shutil.which("cc") is None:
        pytest.skip("host C compiler unavailable")
    obj = tmp_path / "nn.o"
    result = subprocess.run(
        [
            "cc",
            "-std=c11",
            "-O2",
            flag,
            "-I",
            str(ROOT / "firmware/include"),
            "-c",
            str(ROOT / "firmware/micro_classifier_nn.c"),
            "-o",
            str(obj),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "fast math is unsupported" in result.stderr
