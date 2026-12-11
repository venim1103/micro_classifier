"""Dual static INT8 export (C11 weight bundle + opset-13 QDQ ONNX trunk) for Slice 2.

Implements DESIGN.md §14.3 quantization arithmetic and artifact schemas:
- Asymmetric per-tensor signed INT8 activations (`QuantType.QInt8`)
- Symmetric per-output-channel signed INT8 weights (zero-point = 0)
- Exact int32 bias & multiply-accumulate with round-to-nearest-even requantization
- Float32 temperature-folded heads compatible with `firmware/micro_classifier_heads.c`
"""

import hashlib
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import torch
from torch import nn

from export.m1a import OPSET, compare_outputs, cpu_session, export_float, quantize_model
from interface.protocol import (
    CATALOGUE_VERSION,
    CATALOGUES,
    QUESTIONS,
    RULES_CATALOGUE_VERSION,
    RULES_MODEL_VERSION,
    Answer,
    Decision,
    Status,
    encode_decision,
)
from train.models import (
    MicroClassifier,
    _ConvBlock,
    _LinearBlock,
    _PoolBlock,
    fold_student_batchnorm,
    fold_temperatures_into_heads,
)
from train.specs import StudentSpec, TaskSpec
from train.trainer import load_checkpoint

ABI_VERSION = 1
TRAINED_TRUNK_SCHEMA = "micro-classifier/trained-trunk/1"
HARNESS_GOLDEN_SCHEMA = "micro-classifier/harness-golden/1"
WEIGHT_SCALE_FLOOR = 1e-8
ACT_SPAN_FLOOR = 1e-6
BIAS_Q_CLAMP = 2_000_000_000

_SAFE_C_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")

_OP_C_ENUM = {
    "conv2d": "MC_NN_OP_CONV2D",
    "avgpool2d": "MC_NN_OP_AVGPOOL2D",
    "linear": "MC_NN_OP_LINEAR",
}
_ACT_C_ENUM = {
    "none": "MC_NN_ACT_NONE",
    "relu": "MC_NN_ACT_RELU",
}
_ANSWER_TYPE_C_ENUM = {
    "noul": "MC_V0_TYPE_NOUL",
    "choice": "MC_V0_TYPE_CHOICE",
    "score": "MC_V0_TYPE_SCORE",
}


@dataclass(frozen=True)
class QuantizedLayer:
    """Quantized trunk layer mirroring C11 `mc_nn_layer_desc`."""

    op: str
    activation: str
    in_c: int
    in_h: int
    in_w: int
    out_c: int
    out_h: int
    out_w: int
    k_h: int
    k_w: int
    stride_h: int
    stride_w: int
    pad_h: int
    pad_w: int
    groups: int
    in_zero_point: int
    out_zero_point: int
    in_scale: float
    out_scale: float
    weights: np.ndarray | None
    biases: np.ndarray | None
    out_multipliers: np.ndarray | None

    @property
    def const_bytes(self) -> int:
        total = 0
        if self.weights is not None:
            total += self.weights.nbytes
        if self.biases is not None:
            total += self.biases.nbytes
        if self.out_multipliers is not None:
            total += self.out_multipliers.nbytes
        return total


@dataclass(frozen=True)
class QuantizedHead:
    """Float32 temperature-folded head mirroring C11 `mc_nn_head_desc`."""

    question_id: int
    name: str
    answer_type: str
    options: tuple[str, ...]
    weights: np.ndarray
    biases: np.ndarray

    @property
    def option_count(self) -> int:
        return len(self.options)

    @property
    def const_bytes(self) -> int:
        return self.weights.nbytes + self.biases.nbytes


@dataclass(frozen=True)
class QuantizedModel:
    """Complete quantized student model mirroring C11 `mc_nn_model_desc`."""

    abi_version: int
    model_version: int
    catalogue_version: int
    task_spec: TaskSpec
    student_spec: StudentSpec
    input_count: int
    grid_count: int
    aux_count: int
    feature_count: int
    layer_count: int
    spatial_layer_count: int
    head_count: int
    input_zero_point: int
    aux_zero_point: int
    feature_zero_point: int
    input_scale: float
    aux_scale: float
    feature_scale: float
    input_mean: np.ndarray | None
    input_inv_std: np.ndarray | None
    layers: tuple[QuantizedLayer, ...]
    heads: tuple[QuantizedHead, ...]
    required_arena_bytes: int

    @property
    def weight_bytes(self) -> int:
        total = sum(layer.const_bytes for layer in self.layers)
        total += sum(head.const_bytes for head in self.heads)
        if self.input_mean is not None:
            total += self.input_mean.nbytes
        if self.input_inv_std is not None:
            total += self.input_inv_std.nbytes
        return total


def _f32(value: float) -> float:
    return float(np.float32(value))


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_info(path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    return {"bytes": len(raw), "sha256": _sha256_bytes(raw)}


def asymmetric_qparams(
    r_min: float,
    r_max: float,
    *,
    relu: bool = False,
) -> tuple[float, int]:
    """Compute signed INT8 asymmetric (scale, zero_point) including exact 0.0."""
    if not math.isfinite(r_min) or not math.isfinite(r_max):
        raise ValueError("calibration range must be finite")
    lo = 0.0 if relu else min(float(r_min), 0.0)
    hi = max(float(r_max), 0.0)
    span = max(hi - lo, ACT_SPAN_FLOOR)
    scale = _f32(span / 255.0)
    if scale <= 0.0 or not math.isfinite(scale):
        raise ValueError("computed non-positive activation scale")
    zp = int(np.clip(np.rint(-128.0 - lo / scale), -128, 127))
    return scale, zp


def _quantize_f32_to_i8(values: np.ndarray, scale: float, zero_point: int) -> np.ndarray:
    s = float(np.float32(scale))
    q = np.rint(values.astype(np.float64) / s) + zero_point
    return np.clip(q, -128, 127).astype(np.int8)


def _dequantize_i8_to_f32(values: np.ndarray, scale: float, zero_point: int) -> np.ndarray:
    s = float(np.float32(scale))
    shifted = values.astype(np.int32) - zero_point
    return (shifted.astype(np.float64) * s).astype(np.float32)


def _prepare_folded_model(
    model_or_path: MicroClassifier | str | Path,
    *,
    temperatures: dict[str, float] | None = None,
) -> MicroClassifier:
    if isinstance(model_or_path, (str, Path)):
        model, _ = load_checkpoint(model_or_path, folded=True)
    elif isinstance(model_or_path, MicroClassifier):
        model = fold_student_batchnorm(model_or_path)
    else:
        raise TypeError("model_or_path must be a MicroClassifier or checkpoint path")
    if temperatures is not None:
        model = fold_temperatures_into_heads(model, temperatures)
    model.eval()
    return model


def _validate_inputs_matrix(inputs: np.ndarray, expected_dim: int, name: str) -> np.ndarray:
    arr = np.asarray(inputs, dtype=np.float32)
    if arr.ndim != 2 or arr.shape[0] < 1 or arr.shape[1] != expected_dim:
        raise ValueError(f"{name} must have shape (N>=1, {expected_dim}), got {arr.shape}")
    if not np.isfinite(arr).all():
        raise ValueError(f"{name} must contain only finite values")
    return np.ascontiguousarray(arr)


def quantize_student(
    model_or_path: MicroClassifier | str | Path,
    calibration_inputs: np.ndarray,
    *,
    temperatures: dict[str, float] | None = None,
) -> QuantizedModel:
    """Calibrate activations and quantize a folded MicroClassifier per DESIGN.md §14.3."""
    model = _prepare_folded_model(model_or_path, temperatures=temperatures)
    task = model.task_spec
    student = model.student_spec
    resolved = model.resolved

    cal_x = _validate_inputs_matrix(calibration_inputs, task.input_count, "calibration_inputs")
    has_norm = bool(model.has_norm.item())
    if has_norm:
        mean_arr = np.ascontiguousarray(model.input_mean.detach().cpu().numpy(), dtype=np.float32)
        inv_std_arr = np.ascontiguousarray(
            model.input_inv_std.detach().cpu().numpy(), dtype=np.float32
        )
        normed = np.asarray((cal_x - mean_arr) * inv_std_arr, dtype=np.float32)
    else:
        mean_arr = None
        inv_std_arr = None
        normed = cal_x

    # Collect per-layer calibration min/max ranges on the folded float trunk.
    grid_norm = normed[:, : task.grid_count]
    aux_norm = normed[:, task.grid_count :] if task.aux_dim > 0 else None

    layer_ranges: list[tuple[float, float]] = []
    with torch.no_grad():
        if task.is_spatial:
            c, h, w = task.input_shape
            cur = torch.from_numpy(grid_norm.reshape(-1, c, h, w))
            for block in model.spatial_blocks:
                cur = block(cur)
                arr = cur.detach().cpu().numpy()
                layer_ranges.append((float(arr.min()), float(arr.max())))
            feat = cur.flatten(start_dim=1)
            if aux_norm is not None:
                feat = torch.cat((feat, torch.from_numpy(aux_norm)), dim=1)
        else:
            feat = torch.from_numpy(grid_norm)

        for block in model.linear_blocks:
            feat = block(feat)
            arr = feat.detach().cpu().numpy()
            layer_ranges.append((float(arr.min()), float(arr.max())))

    input_scale, input_zp = asymmetric_qparams(float(grid_norm.min()), float(grid_norm.max()))

    spatial_count = resolved.spatial_layer_count
    total_layers = len(resolved.layers)
    has_quantized_aux = task.aux_dim > 0 and spatial_count < total_layers

    # Unified scale/zero-point at the concat boundary when aux feeds post-fusion linear layers.
    if has_quantized_aux:
        assert aux_norm is not None
        sp_min, sp_max = layer_ranges[spatial_count - 1]
        concat_min = min(sp_min, float(aux_norm.min()))
        concat_max = max(sp_max, float(aux_norm.max()))
        aux_scale, aux_zp = asymmetric_qparams(concat_min, concat_max, relu=False)
    else:
        aux_scale, aux_zp = 0.0, 0

    all_blocks: list[nn.Module] = [*model.spatial_blocks, *model.linear_blocks]
    quant_layers: list[QuantizedLayer] = []
    cur_scale, cur_zp = input_scale, input_zp

    for idx, (spec, block) in enumerate(zip(resolved.layers, all_blocks, strict=True)):
        in_scale, in_zp = cur_scale, cur_zp
        is_concat_producer = has_quantized_aux and idx == spatial_count - 1

        if is_concat_producer:
            out_scale, out_zp = aux_scale, aux_zp
        elif spec.op == "avgpool2d":
            out_scale, out_zp = in_scale, in_zp
        else:
            r_min, r_max = layer_ranges[idx]
            out_scale, out_zp = asymmetric_qparams(
                r_min, r_max, relu=(spec.activation == "relu")
            )

        if spec.op == "avgpool2d":
            assert isinstance(block, _PoolBlock)
            quant_layers.append(
                QuantizedLayer(
                    op="avgpool2d",
                    activation="none",
                    in_c=spec.in_c,
                    in_h=spec.in_h,
                    in_w=spec.in_w,
                    out_c=spec.out_c,
                    out_h=spec.out_h,
                    out_w=spec.out_w,
                    k_h=spec.k_h,
                    k_w=spec.k_w,
                    stride_h=spec.stride_h,
                    stride_w=spec.stride_w,
                    pad_h=0,
                    pad_w=0,
                    groups=0,
                    in_zero_point=in_zp,
                    out_zero_point=out_zp,
                    in_scale=in_scale,
                    out_scale=out_scale,
                    weights=None,
                    biases=None,
                    out_multipliers=None,
                )
            )
        else:
            if spec.op == "conv2d":
                assert isinstance(block, _ConvBlock)
                w_fp = block.conv.weight.detach().cpu().numpy().astype(np.float64)
                assert block.conv.bias is not None
                b_fp = block.conv.bias.detach().cpu().numpy().astype(np.float64)
            else:
                assert isinstance(block, _LinearBlock)
                w_fp = block.linear.weight.detach().cpu().numpy().astype(np.float64)
                assert block.linear.bias is not None
                b_fp = block.linear.bias.detach().cpu().numpy().astype(np.float64)

            out_c = spec.out_c
            w_q = np.empty(w_fp.shape, dtype=np.int8)
            b_q = np.empty((out_c,), dtype=np.int32)
            out_mult = np.empty((out_c,), dtype=np.float32)

            for oc in range(out_c):
                row = w_fp[oc]
                max_abs = float(np.max(np.abs(row)))
                w_scale = _f32(max(max_abs / 127.0, WEIGHT_SCALE_FLOOR))
                w_q[oc] = np.clip(np.rint(row / w_scale), -127, 127).astype(np.int8)
                eff_in_scale = float(in_scale) * float(w_scale)
                b_val = float(np.rint(b_fp[oc] / eff_in_scale))
                b_q[oc] = np.int32(np.clip(b_val, -BIAS_Q_CLAMP, BIAS_Q_CLAMP))
                out_mult[oc] = np.float32(eff_in_scale / float(out_scale))

            quant_layers.append(
                QuantizedLayer(
                    op=spec.op,
                    activation=spec.activation,
                    in_c=spec.in_c,
                    in_h=spec.in_h,
                    in_w=spec.in_w,
                    out_c=spec.out_c,
                    out_h=spec.out_h,
                    out_w=spec.out_w,
                    k_h=spec.k_h,
                    k_w=spec.k_w,
                    stride_h=spec.stride_h,
                    stride_w=spec.stride_w,
                    pad_h=spec.pad_h,
                    pad_w=spec.pad_w,
                    groups=spec.groups if spec.op == "conv2d" else 0,
                    in_zero_point=in_zp,
                    out_zero_point=out_zp,
                    in_scale=in_scale,
                    out_scale=out_scale,
                    weights=np.ascontiguousarray(w_q),
                    biases=np.ascontiguousarray(b_q),
                    out_multipliers=np.ascontiguousarray(out_mult),
                )
            )

        cur_scale, cur_zp = out_scale, out_zp

    feature_scale = quant_layers[-1].out_scale
    feature_zp = quant_layers[-1].out_zero_point

    quant_heads: list[QuantizedHead] = []
    for head_spec, head_layer in zip(task.heads, model.heads, strict=True):
        assert isinstance(head_layer, nn.Linear)
        assert head_layer.bias is not None
        quant_heads.append(
            QuantizedHead(
                question_id=head_spec.question_id,
                name=head_spec.name,
                answer_type=head_spec.answer_type,
                options=head_spec.options,
                weights=np.ascontiguousarray(
                    head_layer.weight.detach().cpu().numpy(), dtype=np.float32
                ),
                biases=np.ascontiguousarray(
                    head_layer.bias.detach().cpu().numpy(), dtype=np.float32
                ),
            )
        )

    return QuantizedModel(
        abi_version=ABI_VERSION,
        model_version=student.model_version,
        catalogue_version=task.catalogue_version,
        task_spec=task,
        student_spec=student,
        input_count=task.input_count,
        grid_count=task.grid_count,
        aux_count=task.aux_dim,
        feature_count=resolved.feature_count,
        layer_count=total_layers,
        spatial_layer_count=spatial_count,
        head_count=len(quant_heads),
        input_zero_point=input_zp,
        aux_zero_point=aux_zp,
        feature_zero_point=feature_zp,
        input_scale=input_scale,
        aux_scale=aux_scale,
        feature_scale=feature_scale,
        input_mean=mean_arr,
        input_inv_std=inv_std_arr,
        layers=tuple(quant_layers),
        heads=tuple(quant_heads),
        required_arena_bytes=resolved.required_arena_bytes,
    )


def _ref_conv2d(layer: QuantizedLayer, x_q: np.ndarray) -> np.ndarray:
    """Bit-exact §14.3 INT8 Conv2D (groups=1 or depthwise groups=in_c)."""
    assert layer.weights is not None
    assert layer.biases is not None
    assert layer.out_multipliers is not None
    batch = x_q.shape[0]
    x_shifted = (
        x_q.reshape(batch, layer.in_c, layer.in_h, layer.in_w).astype(np.int32)
        - layer.in_zero_point
    )
    if layer.pad_h > 0 or layer.pad_w > 0:
        x_shifted = np.pad(
            x_shifted,
            ((0, 0), (0, 0), (layer.pad_h, layer.pad_h), (layer.pad_w, layer.pad_w)),
            mode="constant",
            constant_values=0,
        )
    w_i32 = layer.weights.astype(np.int32)
    b_i32 = layer.biases.astype(np.int32)
    mult = layer.out_multipliers.astype(np.float64)
    q_min = layer.out_zero_point if layer.activation == "relu" else -128

    in_per_group = layer.in_c // layer.groups
    out_per_group = layer.out_c // layer.groups
    out = np.empty((batch, layer.out_c, layer.out_h, layer.out_w), dtype=np.int8)

    for oc in range(layer.out_c):
        g = oc // out_per_group
        ic0 = g * in_per_group
        ic1 = ic0 + in_per_group
        w_oc = w_i32[oc]  # (in_per_group, k_h, k_w)
        b_oc = int(b_i32[oc])
        m_oc = float(mult[oc])
        for oh in range(layer.out_h):
            ih0 = oh * layer.stride_h
            ih1 = ih0 + layer.k_h
            for ow in range(layer.out_w):
                iw0 = ow * layer.stride_w
                iw1 = iw0 + layer.k_w
                patch = x_shifted[:, ic0:ic1, ih0:ih1, iw0:iw1]
                acc = b_oc + np.sum(patch * w_oc[None, ...], axis=(1, 2, 3), dtype=np.int32)
                y_q = np.rint(acc.astype(np.float64) * m_oc) + layer.out_zero_point
                out[:, oc, oh, ow] = np.clip(y_q, q_min, 127).astype(np.int8)

    return out.reshape(batch, -1)


def _ref_avgpool2d(layer: QuantizedLayer, x_q: np.ndarray) -> np.ndarray:
    """Bit-exact §14.3 INT8 AvgPool2D."""
    batch = x_q.shape[0]
    x_shifted = (
        x_q.reshape(batch, layer.in_c, layer.in_h, layer.in_w).astype(np.int32)
        - layer.in_zero_point
    )
    window_n = float(layer.k_h * layer.k_w)
    ratio = float(np.float32(layer.in_scale)) / float(np.float32(layer.out_scale))
    out = np.empty((batch, layer.out_c, layer.out_h, layer.out_w), dtype=np.int8)

    for oh in range(layer.out_h):
        ih0 = oh * layer.stride_h
        ih1 = ih0 + layer.k_h
        for ow in range(layer.out_w):
            iw0 = ow * layer.stride_w
            iw1 = iw0 + layer.k_w
            acc = np.sum(x_shifted[:, :, ih0:ih1, iw0:iw1], axis=(2, 3), dtype=np.int32)
            scaled = (acc.astype(np.float64) / window_n) * ratio
            y_q = np.rint(scaled) + layer.out_zero_point
            out[:, :, oh, ow] = np.clip(y_q, -128, 127).astype(np.int8)

    return out.reshape(batch, -1)


def _ref_linear(layer: QuantizedLayer, x_q: np.ndarray) -> np.ndarray:
    """Bit-exact §14.3 INT8 Linear with per-output-channel requantization."""
    assert layer.weights is not None
    assert layer.biases is not None
    assert layer.out_multipliers is not None
    x_shifted = x_q.astype(np.int32) - layer.in_zero_point
    w_i32 = layer.weights.astype(np.int32)
    b_i32 = layer.biases.astype(np.int32)
    mult = layer.out_multipliers.astype(np.float64)
    q_min = layer.out_zero_point if layer.activation == "relu" else -128

    acc = (x_shifted @ w_i32.T).astype(np.int32) + b_i32[None, :]
    y_q = np.rint(acc.astype(np.float64) * mult[None, :]) + layer.out_zero_point
    return np.clip(y_q, q_min, 127).astype(np.int8)


def _stable_sigmoid_f32(logit: float) -> np.ndarray:
    z = float(np.float32(logit))
    if z >= 0.0:
        e = math.exp(-z)
        p_true = 1.0 / (1.0 + e)
        p_false = e / (1.0 + e)
    else:
        e = math.exp(z)
        p_true = e / (1.0 + e)
        p_false = 1.0 / (1.0 + e)
    return np.array([np.float32(p_false), np.float32(p_true)], dtype=np.float32)


def _stable_softmax_f32(logits: np.ndarray) -> np.ndarray:
    vals = logits.astype(np.float64)
    shifted = vals - float(np.max(vals))
    exps = np.exp(shifted)
    return (exps / float(np.sum(exps))).astype(np.float32)


def _jev_confidence(answer_type: str, probs: np.ndarray) -> float:
    """Match firmware `mc_v0_answer_confidence()` and `interface/protocol.py`."""
    if answer_type == "noul":
        return -1.0
    p = probs.astype(np.float64)
    k = len(p)
    mode = int(np.argmax(p))
    if answer_type == "choice":
        uniform = 1.0 / k
        expected = (float(p[mode]) - uniform) / (1.0 - uniform)
    elif answer_type == "score":
        distances = np.abs(np.arange(k, dtype=np.float64) - float(mode))
        deviation = float(np.sum(p * distances))
        uniform_mad = float(np.sum(distances)) / k
        expected = 1.0 - deviation / uniform_mad
    else:
        raise ValueError(f"unsupported answer_type: {answer_type!r}")
    return float(max(0.0, expected))


def run_quantized_reference(qmodel: QuantizedModel, inputs: np.ndarray) -> dict[str, Any]:
    """Run bit-exact Python reference matching C11 `mc_nn_trunk_cpu` + `mc_nn_infer`."""
    x = _validate_inputs_matrix(inputs, qmodel.input_count, "inputs")
    batch = x.shape[0]
    if qmodel.input_mean is not None and qmodel.input_inv_std is not None:
        normed = np.asarray((x - qmodel.input_mean) * qmodel.input_inv_std, dtype=np.float32)
    else:
        normed = x

    grid_norm = normed[:, : qmodel.grid_count]
    aux_norm = normed[:, qmodel.grid_count :] if qmodel.aux_count > 0 else None

    cur_q = _quantize_f32_to_i8(grid_norm, qmodel.input_scale, qmodel.input_zero_point)
    layer_outputs_i8: list[np.ndarray] = []

    for idx, layer in enumerate(qmodel.layers):
        if layer.op == "conv2d":
            cur_q = _ref_conv2d(layer, cur_q)
        elif layer.op == "avgpool2d":
            cur_q = _ref_avgpool2d(layer, cur_q)
        elif layer.op == "linear":
            cur_q = _ref_linear(layer, cur_q)
        else:
            raise ValueError(f"unsupported op: {layer.op!r}")
        layer_outputs_i8.append(cur_q.copy())

        if (
            qmodel.aux_count > 0
            and qmodel.spatial_layer_count < qmodel.layer_count
            and idx == qmodel.spatial_layer_count - 1
        ):
            assert aux_norm is not None
            aux_q = _quantize_f32_to_i8(aux_norm, qmodel.aux_scale, qmodel.aux_zero_point)
            cur_q = np.concatenate((cur_q, aux_q), axis=1)

    trunk_features = _dequantize_i8_to_f32(
        cur_q, qmodel.feature_scale, qmodel.feature_zero_point
    )
    if qmodel.aux_count > 0 and qmodel.spatial_layer_count == qmodel.layer_count:
        assert aux_norm is not None
        features = np.concatenate((trunk_features, aux_norm), axis=1).astype(np.float32)
    else:
        features = trunk_features

    logits_by_head: dict[str, np.ndarray] = {}
    probs_by_head: dict[str, np.ndarray] = {}
    selected_by_head: dict[str, np.ndarray] = {}
    confidence_by_head: dict[str, np.ndarray] = {}

    feat_f64 = features.astype(np.float64)
    for head in qmodel.heads:
        w_f64 = head.weights.astype(np.float64)
        b_f64 = head.biases.astype(np.float64)
        logits = (feat_f64 @ w_f64.T + b_f64[None, :]).astype(np.float32)
        logits_by_head[head.name] = logits

        probs = np.empty((batch, head.option_count), dtype=np.float32)
        sel = np.empty((batch,), dtype=np.int64)
        conf = np.empty((batch,), dtype=np.float32)
        for b_idx in range(batch):
            if head.answer_type == "noul":
                p = _stable_sigmoid_f32(float(logits[b_idx, 0]))
            else:
                p = _stable_softmax_f32(logits[b_idx])
            probs[b_idx] = p
            sel[b_idx] = int(np.argmax(p))
            conf[b_idx] = np.float32(_jev_confidence(head.answer_type, p))
        probs_by_head[head.name] = probs
        selected_by_head[head.name] = sel
        confidence_by_head[head.name] = conf

    return {
        "final_trunk_i8": cur_q,
        "layer_outputs_i8": layer_outputs_i8,
        "features": features,
        "logits": logits_by_head,
        "probabilities": probs_by_head,
        "selected": selected_by_head,
        "confidence": confidence_by_head,
    }


def _c_float_literal(value: float) -> str:
    v = float(np.float32(value))
    if v == 0.0:
        return "0.0f"
    text = f"{v:.9g}"
    if "." not in text and "e" not in text and "E" not in text:
        text += ".0"
    return text + "f"


def _format_c_array(items: list[str], per_line: int = 12) -> str:
    lines: list[str] = []
    for start in range(0, len(items), per_line):
        lines.append("    " + ", ".join(items[start : start + per_line]))
    return ",\n".join(lines)


def _c_i8_literal(val: int) -> str:
    if val == -128:
        return "(int8_t)(-128)"
    return f"INT8_C({val})"


def _validate_model_name(model_name: str) -> str:
    if not isinstance(model_name, str) or not _SAFE_C_NAME_RE.fullmatch(model_name):
        raise ValueError(
            "model_name must match ^[a-z][a-z0-9_]{0,47}$ for safe C11 identifiers"
        )
    return model_name


def render_c11_weights(qmodel: QuantizedModel, model_name: str) -> tuple[str, str]:
    """Render zero-HAL ISO C11 `<model>_weights.h` and `<model>_weights.c`."""
    name = _validate_model_name(model_name)
    upper = name.upper()
    guard = f"MC_MODEL_{upper}_WEIGHTS_H"

    header_lines = [
        f"#ifndef {guard}",
        f"#define {guard}",
        "",
        '#include "micro_classifier_nn.h"',
        "",
        f"#define MC_MODEL_{upper}_INPUT_COUNT UINT16_C({qmodel.input_count})",
        f"#define MC_MODEL_{upper}_GRID_COUNT UINT16_C({qmodel.grid_count})",
        f"#define MC_MODEL_{upper}_AUX_COUNT UINT16_C({qmodel.aux_count})",
        f"#define MC_MODEL_{upper}_FEATURE_COUNT UINT16_C({qmodel.feature_count})",
        f"#define MC_MODEL_{upper}_LAYER_COUNT UINT16_C({qmodel.layer_count})",
        f"#define MC_MODEL_{upper}_HEAD_COUNT UINT16_C({qmodel.head_count})",
        f"#define MC_MODEL_{upper}_REQUIRED_ARENA_BYTES UINT32_C({qmodel.required_arena_bytes})",
        f"#define MC_MODEL_{upper}_WEIGHT_BYTES UINT32_C({qmodel.weight_bytes})",
        "",
        f"extern const mc_nn_model_desc {name}_model_desc;",
        "",
        f"#endif /* {guard} */",
        "",
    ]

    src: list[str] = [
        f'#include "{name}_weights.h"',
        "",
        "#include <stddef.h>",
        "#include <stdint.h>",
        "",
    ]

    if qmodel.input_mean is not None and qmodel.input_inv_std is not None:
        mean_items = [_c_float_literal(float(v)) for v in qmodel.input_mean.ravel()]
        inv_items = [_c_float_literal(float(v)) for v in qmodel.input_inv_std.ravel()]
        src.extend(
            [
                f"static const float {name}_input_mean[{len(mean_items)}] = {{",
                _format_c_array(mean_items, per_line=8),
                "};",
                "",
                f"static const float {name}_input_inv_std[{len(inv_items)}] = {{",
                _format_c_array(inv_items, per_line=8),
                "};",
                "",
            ]
        )

    for idx, layer in enumerate(qmodel.layers):
        if layer.weights is not None:
            w_items = [_c_i8_literal(int(v)) for v in layer.weights.ravel()]
            src.extend(
                [
                    f"static const int8_t {name}_l{idx}_weights[{len(w_items)}] = {{",
                    _format_c_array(w_items, per_line=12),
                    "};",
                    "",
                ]
            )
        if layer.biases is not None:
            b_items = [f"INT32_C({int(v)})" for v in layer.biases.ravel()]
            src.extend(
                [
                    f"static const int32_t {name}_l{idx}_biases[{len(b_items)}] = {{",
                    _format_c_array(b_items, per_line=8),
                    "};",
                    "",
                ]
            )
        if layer.out_multipliers is not None:
            m_items = [_c_float_literal(float(v)) for v in layer.out_multipliers.ravel()]
            src.extend(
                [
                    f"static const float {name}_l{idx}_multipliers[{len(m_items)}] = {{",
                    _format_c_array(m_items, per_line=8),
                    "};",
                    "",
                ]
            )

    for idx, head in enumerate(qmodel.heads):
        hw_items = [_c_float_literal(float(v)) for v in head.weights.ravel()]
        hb_items = [_c_float_literal(float(v)) for v in head.biases.ravel()]
        src.extend(
            [
                f"static const float {name}_h{idx}_weights[{len(hw_items)}] = {{",
                _format_c_array(hw_items, per_line=8),
                "};",
                "",
                f"static const float {name}_h{idx}_biases[{len(hb_items)}] = {{",
                _format_c_array(hb_items, per_line=8),
                "};",
                "",
            ]
        )

    src.append(f"static const mc_nn_layer_desc {name}_layers[{qmodel.layer_count}] = {{")
    for idx, layer in enumerate(qmodel.layers):
        w_ptr = f"{name}_l{idx}_weights" if layer.weights is not None else "NULL"
        w_cnt = layer.weights.size if layer.weights is not None else 0
        b_ptr = f"{name}_l{idx}_biases" if layer.biases is not None else "NULL"
        b_cnt = layer.biases.size if layer.biases is not None else 0
        m_ptr = f"{name}_l{idx}_multipliers" if layer.out_multipliers is not None else "NULL"
        m_cnt = layer.out_multipliers.size if layer.out_multipliers is not None else 0
        src.extend(
            [
                "    {",
                f"        .op = {_OP_C_ENUM[layer.op]},",
                f"        .activation = {_ACT_C_ENUM[layer.activation]},",
                f"        .in_c = UINT16_C({layer.in_c}),",
                f"        .in_h = UINT16_C({layer.in_h}),",
                f"        .in_w = UINT16_C({layer.in_w}),",
                f"        .out_c = UINT16_C({layer.out_c}),",
                f"        .out_h = UINT16_C({layer.out_h}),",
                f"        .out_w = UINT16_C({layer.out_w}),",
                f"        .k_h = UINT8_C({layer.k_h}),",
                f"        .k_w = UINT8_C({layer.k_w}),",
                f"        .stride_h = UINT8_C({layer.stride_h}),",
                f"        .stride_w = UINT8_C({layer.stride_w}),",
                f"        .pad_h = UINT8_C({layer.pad_h}),",
                f"        .pad_w = UINT8_C({layer.pad_w}),",
                f"        .groups = UINT8_C({layer.groups}),",
                f"        .in_zero_point = {_c_i8_literal(layer.in_zero_point)},",
                f"        .out_zero_point = {_c_i8_literal(layer.out_zero_point)},",
                f"        .in_scale = {_c_float_literal(layer.in_scale)},",
                f"        .out_scale = {_c_float_literal(layer.out_scale)},",
                f"        .weights = {w_ptr},",
                f"        .weight_count = {w_cnt}u,",
                f"        .biases = {b_ptr},",
                f"        .bias_count = {b_cnt}u,",
                f"        .out_multipliers = {m_ptr},",
                f"        .multiplier_count = {m_cnt}u,",
                "    },",
            ]
        )
    src.extend(["};", ""])

    src.append(f"static const mc_nn_head_desc {name}_heads[{qmodel.head_count}] = {{")
    for idx, head in enumerate(qmodel.heads):
        src.extend(
            [
                "    {",
                f"        .question_id = UINT8_C({head.question_id}),",
                f"        .answer_type = {_ANSWER_TYPE_C_ENUM[head.answer_type]},",
                f"        .option_count = UINT8_C({head.option_count}),",
                "        ._pad = UINT8_C(0),",
                f"        .weights = {name}_h{idx}_weights,",
                f"        .weight_count = {head.weights.size}u,",
                f"        .biases = {name}_h{idx}_biases,",
                f"        .bias_count = {head.biases.size}u,",
                "    },",
            ]
        )
    src.extend(["};", ""])

    mean_ptr = f"{name}_input_mean" if qmodel.input_mean is not None else "NULL"
    inv_ptr = f"{name}_input_inv_std" if qmodel.input_inv_std is not None else "NULL"
    src.extend(
        [
            f"const mc_nn_model_desc {name}_model_desc = {{",
            "    .abi_version = MC_NN_ABI_VERSION,",
            f"    .model_version = UINT16_C({qmodel.model_version}),",
            f"    .catalogue_version = UINT16_C({qmodel.catalogue_version}),",
            f"    .input_count = UINT16_C({qmodel.input_count}),",
            f"    .grid_count = UINT16_C({qmodel.grid_count}),",
            f"    .aux_count = UINT16_C({qmodel.aux_count}),",
            f"    .feature_count = UINT16_C({qmodel.feature_count}),",
            f"    .layer_count = UINT16_C({qmodel.layer_count}),",
            f"    .spatial_layer_count = UINT16_C({qmodel.spatial_layer_count}),",
            f"    .head_count = UINT16_C({qmodel.head_count}),",
            f"    .input_zero_point = {_c_i8_literal(qmodel.input_zero_point)},",
            f"    .aux_zero_point = {_c_i8_literal(qmodel.aux_zero_point)},",
            f"    .feature_zero_point = {_c_i8_literal(qmodel.feature_zero_point)},",
            "    ._pad = UINT8_C(0),",
            f"    .input_scale = {_c_float_literal(qmodel.input_scale)},",
            f"    .aux_scale = {_c_float_literal(qmodel.aux_scale)},",
            f"    .feature_scale = {_c_float_literal(qmodel.feature_scale)},",
            f"    .input_mean = {mean_ptr},",
            f"    .input_inv_std = {inv_ptr},",
            f"    .layers = {name}_layers,",
            f"    .heads = {name}_heads,",
            f"    .required_arena_bytes = {qmodel.required_arena_bytes}u,",
            "};",
            "",
        ]
    )

    return "\n".join(header_lines), "\n".join(src)


class _TrunkExportModule(nn.Module):
    """Static-shape float trunk wrapper for opset-13 ONNX + QDQ export."""

    def __init__(self, folded_model: MicroClassifier) -> None:
        super().__init__()
        self.task = folded_model.task_spec
        self.has_norm = bool(folded_model.has_norm.item())
        self.spatial_blocks = folded_model.spatial_blocks
        self.linear_blocks = folded_model.linear_blocks
        if self.has_norm:
            if self.task.is_spatial and self.task.aux_dim == 0:
                c, h, w = self.task.input_shape
                mean_t = folded_model.input_mean.detach().reshape(1, c, h, w)
                inv_t = folded_model.input_inv_std.detach().reshape(1, c, h, w)
            else:
                mean_t = folded_model.input_mean.detach().reshape(1, self.task.input_count)
                inv_t = folded_model.input_inv_std.detach().reshape(1, self.task.input_count)
            self.register_buffer("norm_mean", mean_t)
            self.register_buffer("norm_inv_std", inv_t)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        if self.has_norm:
            x = (x - self.norm_mean) * self.norm_inv_std
        if self.task.is_spatial:
            c, h, w = self.task.input_shape
            if self.task.aux_dim == 0:
                cur = x
                for block in self.spatial_blocks:
                    cur = block(cur)
                feat = cur.reshape(1, -1)
            else:
                grid = x[:, : self.task.grid_count].reshape(1, c, h, w)
                aux = x[:, self.task.grid_count :]
                cur = grid
                for block in self.spatial_blocks:
                    cur = block(cur)
                feat = torch.cat((cur.reshape(1, -1), aux), dim=1)
        else:
            feat = x
        for block in self.linear_blocks:
            feat = block(feat)
        return feat


def _format_onnx_sample(task: TaskSpec, row: np.ndarray) -> np.ndarray:
    if task.is_spatial and task.aux_dim == 0:
        c, h, w = task.input_shape
        return np.ascontiguousarray(row.reshape(1, c, h, w), dtype=np.float32)
    return np.ascontiguousarray(row.reshape(1, task.input_count), dtype=np.float32)


def export_onnx_trunk(
    folded_model: MicroClassifier,
    calibration_inputs: np.ndarray,
    output_dir: str | Path,
    model_name: str,
) -> dict[str, Any]:
    """Export static opset-13 float and signed INT8 QDQ ONNX trunk."""
    name = _validate_model_name(model_name)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    task = folded_model.task_spec
    cal_x = _validate_inputs_matrix(calibration_inputs, task.input_count, "calibration_inputs")

    trunk = _TrunkExportModule(folded_model).requires_grad_(False).eval()
    float_path = out / f"{name}_trunk_float.onnx"
    int8_path = out / f"{name}_trunk_int8.onnx"
    prepared_path = int8_path.with_name(int8_path.stem + ".prepared.onnx")

    sample0 = _format_onnx_sample(task, cal_x[0])
    float_info = export_float(trunk, torch.from_numpy(sample0), float_path, opset=OPSET)
    feeds = [{"input": _format_onnx_sample(task, row)} for row in cal_x]
    int8_info = quantize_model(float_path, feeds, int8_path)

    return {
        "float_path": float_path,
        "prepared_path": prepared_path,
        "int8_path": int8_path,
        "float_graph": float_info,
        "int8_graph": int8_info,
    }


def _maybe_encode_wire_frame(
    qmodel: QuantizedModel,
    quant_ref: dict[str, Any],
    sample_idx: int,
) -> str | None:
    """Encode a protocol v0 decision frame when head catalogue & model_version are wire-valid."""
    cat = qmodel.catalogue_version
    if cat not in CATALOGUES:
        return None
    if cat == RULES_CATALOGUE_VERSION and qmodel.model_version != RULES_MODEL_VERSION:
        return None
    if cat == CATALOGUE_VERSION and qmodel.model_version == 0:
        return None
    expected_qids = list(CATALOGUES[cat])
    actual_qids = [h.question_id for h in qmodel.heads]
    if actual_qids != expected_qids:
        return None
    answers: list[Answer] = []
    for head in qmodel.heads:
        exp_type, exp_opts = QUESTIONS[head.question_id]
        if head.option_count != len(exp_opts) or head.answer_type != exp_type.name.lower():
            return None
        probs = tuple(float(v) for v in quant_ref["probabilities"][head.name][sample_idx])
        sel = int(quant_ref["selected"][head.name][sample_idx])
        answers.append(Answer(head.question_id, probs, sel))
    dec = Decision(
        sequence=sample_idx + 1,
        timestamp_us=(sample_idx + 1) * 50_000,
        latency_us=0,
        status=Status.OK,
        model_version=qmodel.model_version,
        catalogue_version=cat,
        answers=tuple(answers),
    )
    return encode_decision(dec).hex()


def export_student_bundle(
    model_or_path: MicroClassifier | str | Path,
    model_name: str,
    output_dir: str | Path,
    *,
    calibration_inputs: np.ndarray,
    evaluation_inputs: np.ndarray,
    temperatures: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Emit dual INT8 C11 weights, opset-13 QDQ ONNX trunk, golden JSON, and manifest."""
    name = _validate_model_name(model_name)
    out = Path(output_dir)
    if out.exists() and any(out.iterdir()):
        raise FileExistsError(f"export output directory must be empty or new: {out}")
    out.mkdir(parents=True, exist_ok=True)

    folded_model = _prepare_folded_model(model_or_path, temperatures=temperatures)
    task = folded_model.task_spec
    cal_x = _validate_inputs_matrix(calibration_inputs, task.input_count, "calibration_inputs")
    eval_x = _validate_inputs_matrix(evaluation_inputs, task.input_count, "evaluation_inputs")

    # 1. Calibrate & quantize for C11 Cortex-M55 CPU executor
    qmodel = quantize_student(folded_model, cal_x)
    header_txt, source_txt = render_c11_weights(qmodel, name)
    header_path = out / f"{name}_weights.h"
    source_path = out / f"{name}_weights.c"
    header_path.write_text(header_txt, encoding="utf-8")
    source_path.write_text(source_txt, encoding="utf-8")

    # 2. Export static opset-13 float + signed INT8 QDQ ONNX trunk
    onnx_res = export_onnx_trunk(folded_model, cal_x, out, name)

    # 3. Evaluate float PyTorch, Python INT8 CPU ref, ORT float, and ORT INT8 QDQ
    with torch.no_grad():
        eval_t = torch.from_numpy(eval_x)
        float_features = folded_model.extract_features(eval_t).cpu().numpy().astype(np.float32)
        float_logits_t = folded_model(eval_t)
        float_probs_t = folded_model.predict_probabilities(eval_t)
        float_logits = {
            h.name: float_logits_t[h.name].cpu().numpy().astype(np.float32) for h in task.heads
        }
        float_probs = {
            h.name: float_probs_t[h.name].cpu().numpy().astype(np.float32) for h in task.heads
        }

    quant_ref = run_quantized_reference(qmodel, eval_x)

    float_sess = cpu_session(onnx_res["float_path"])
    int8_sess = cpu_session(onnx_res["int8_path"])
    ort_float_feats = np.vstack(
        [float_sess.run(None, {"input": _format_onnx_sample(task, row)})[0] for row in eval_x]
    ).astype(np.float32)
    ort_qdq_feats = np.vstack(
        [int8_sess.run(None, {"input": _format_onnx_sample(task, row)})[0] for row in eval_x]
    ).astype(np.float32)

    # Parity metrics
    feat_err_c11 = compare_outputs(float_features, quant_ref["features"])
    feat_err_ort_float = compare_outputs(float_features, ort_float_feats)
    feat_err_ort_qdq = compare_outputs(float_features, ort_qdq_feats)

    head_parity: dict[str, Any] = {}
    for head in task.heads:
        fp_p = float_probs[head.name]
        q_p = quant_ref["probabilities"][head.name]
        fp_sel = fp_p.argmax(axis=1)
        q_sel = quant_ref["selected"][head.name]
        head_parity[head.name] = {
            "probability_error": compare_outputs(fp_p, q_p),
            "argmax_agreement": float(np.mean(fp_sel == q_sel)),
            "argmax_flips": int(np.sum(fp_sel != q_sel)),
        }

    # 4. Write <model>_golden.json
    samples: list[dict[str, Any]] = []
    for i in range(eval_x.shape[0]):
        layer_digests = [
            _sha256_bytes(arr[i].tobytes(order="C")) for arr in quant_ref["layer_outputs_i8"]
        ]
        samples.append(
            {
                "index": i,
                "input": [float(v) for v in eval_x[i]],
                "float_features": [float(v) for v in float_features[i]],
                "float_logits": {
                    h.name: [float(v) for v in float_logits[h.name][i]] for h in task.heads
                },
                "float_probabilities": {
                    h.name: [float(v) for v in float_probs[h.name][i]] for h in task.heads
                },
                "quant_layer_sha256": layer_digests,
                "quant_final_trunk_i8": [int(v) for v in quant_ref["final_trunk_i8"][i]],
                "quant_features": [float(v) for v in quant_ref["features"][i]],
                "quant_logits": {
                    h.name: [float(v) for v in quant_ref["logits"][h.name][i]]
                    for h in task.heads
                },
                "quant_probabilities": {
                    h.name: [float(v) for v in quant_ref["probabilities"][h.name][i]]
                    for h in task.heads
                },
                "quant_selected": {
                    h.name: int(quant_ref["selected"][h.name][i]) for h in task.heads
                },
                "quant_confidence": {
                    h.name: float(quant_ref["confidence"][h.name][i]) for h in task.heads
                },
                "ort_qdq_features": [float(v) for v in ort_qdq_feats[i]],
                "wire_frame_hex": _maybe_encode_wire_frame(qmodel, quant_ref, i),
            }
        )

    golden_payload = {
        "schema": HARNESS_GOLDEN_SCHEMA,
        "model_name": name,
        "abi_version": qmodel.abi_version,
        "model_version": qmodel.model_version,
        "catalogue_version": qmodel.catalogue_version,
        "task_spec": task.to_dict(),
        "student_spec": qmodel.student_spec.to_dict(),
        "input_count": qmodel.input_count,
        "grid_count": qmodel.grid_count,
        "aux_count": qmodel.aux_count,
        "feature_count": qmodel.feature_count,
        "required_arena_bytes": qmodel.required_arena_bytes,
        "weight_bytes": qmodel.weight_bytes,
        "qualification_flags": {
            "training_approved": False,
            "real_input_qualified": False,
            "safety_qualified": False,
            "command_admission_qualified": False,
        },
        "samples": samples,
    }
    golden_path = out / f"{name}_golden.json"
    golden_path.write_text(
        json.dumps(golden_payload, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )

    # 5. Write <model>_manifest.json
    artifact_paths = (
        header_path,
        source_path,
        onnx_res["float_path"],
        onnx_res["prepared_path"],
        onnx_res["int8_path"],
        golden_path,
    )
    artifacts = {p.name: _file_info(p) for p in artifact_paths}

    manifest = {
        "schema": TRAINED_TRUNK_SCHEMA,
        "model_name": name,
        "untrained": False,
        "abi_version": qmodel.abi_version,
        "model_version": qmodel.model_version,
        "catalogue_version": qmodel.catalogue_version,
        "task_name": task.name,
        "trunk_type": qmodel.student_spec.trunk_type,
        "calibration_samples": cal_x.shape[0],
        "evaluation_samples": eval_x.shape[0],
        "memory": {
            "weight_bytes": qmodel.weight_bytes,
            "required_arena_bytes": qmodel.required_arena_bytes,
            "feature_buffer_bytes": qmodel.feature_count * 4,
            "total_caller_scratch_bytes": qmodel.required_arena_bytes + qmodel.feature_count * 4,
        },
        "onnx": {
            "opset": OPSET,
            "float_graph": onnx_res["float_graph"],
            "int8_graph": onnx_res["int8_graph"],
        },
        "parity": {
            "float_vs_c11_int8_features": feat_err_c11,
            "float_vs_ort_float_features": feat_err_ort_float,
            "float_vs_ort_qdq_features": feat_err_ort_qdq,
            "heads": head_parity,
        },
        "qualification_flags": {
            "training_approved": False,
            "real_input_qualified": False,
            "safety_qualified": False,
            "command_admission_qualified": False,
        },
        "artifacts": artifacts,
    }
    manifest_path = out / f"{name}_manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return manifest


__all__ = [
    "ABI_VERSION",
    "HARNESS_GOLDEN_SCHEMA",
    "TRAINED_TRUNK_SCHEMA",
    "QuantizedHead",
    "QuantizedLayer",
    "QuantizedModel",
    "asymmetric_qparams",
    "export_onnx_trunk",
    "export_student_bundle",
    "quantize_student",
    "render_c11_weights",
    "run_quantized_reference",
]
