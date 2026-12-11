"""STM32-friendly PyTorch student models, BatchNorm folding, and temperature folding."""

import copy
import math

import torch
from torch import nn

from train.specs import ResolvedLayer, StudentSpec, TaskSpec, resolve_architecture


class _ConvBlock(nn.Module):
    def __init__(self, spec: ResolvedLayer) -> None:
        super().__init__()
        self.spec = spec
        self.conv = nn.Conv2d(
            in_channels=spec.in_c,
            out_channels=spec.out_c,
            kernel_size=(spec.k_h, spec.k_w),
            stride=(spec.stride_h, spec.stride_w),
            padding=(spec.pad_h, spec.pad_w),
            groups=spec.groups,
            bias=True,
        )
        self.bn = nn.BatchNorm2d(spec.out_c) if spec.batch_norm else None
        self.activation = spec.activation

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        y = self.conv(x)
        if self.bn is not None:
            y = self.bn(y)
        if self.activation == "relu":
            y = torch.relu(y)
        return y


class _PoolBlock(nn.Module):
    def __init__(self, spec: ResolvedLayer) -> None:
        super().__init__()
        self.spec = spec
        self.pool = nn.AvgPool2d(
            kernel_size=(spec.k_h, spec.k_w),
            stride=(spec.stride_h, spec.stride_w),
            padding=0,
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.pool(x)


class _LinearBlock(nn.Module):
    def __init__(self, spec: ResolvedLayer, dropout: float = 0.0) -> None:
        super().__init__()
        self.spec = spec
        self.linear = nn.Linear(spec.in_c, spec.out_c, bias=True)
        self.bn = nn.BatchNorm1d(spec.out_c) if spec.batch_norm else None
        self.activation = spec.activation
        self.dropout = nn.Dropout(dropout) if dropout > 0.0 else None

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        y = self.linear(x)
        if self.bn is not None:
            y = self.bn(y)
        if self.activation == "relu":
            y = torch.relu(y)
        if self.dropout is not None:
            y = self.dropout(y)
        return y


def fold_batchnorm_conv2d(conv: nn.Conv2d, bn: nn.BatchNorm2d) -> nn.Conv2d:
    """Fold eval-mode BatchNorm2d exactly into a fresh Conv2d layer."""
    if bn.running_mean is None or bn.running_var is None:
        raise ValueError("BatchNorm2d requires running statistics for folding")
    folded = nn.Conv2d(
        in_channels=conv.in_channels,
        out_channels=conv.out_channels,
        kernel_size=conv.kernel_size,
        stride=conv.stride,
        padding=conv.padding,
        dilation=conv.dilation,
        groups=conv.groups,
        bias=True,
    )
    with torch.no_grad():
        w = conv.weight.detach().to(dtype=torch.float64)
        b = (
            conv.bias.detach().to(dtype=torch.float64)
            if conv.bias is not None
            else torch.zeros(conv.out_channels, dtype=torch.float64, device=w.device)
        )
        mean = bn.running_mean.detach().to(dtype=torch.float64)
        var = bn.running_var.detach().to(dtype=torch.float64)
        gamma = (
            bn.weight.detach().to(dtype=torch.float64)
            if bn.weight is not None
            else torch.ones_like(mean)
        )
        beta = (
            bn.bias.detach().to(dtype=torch.float64)
            if bn.bias is not None
            else torch.zeros_like(mean)
        )
        scale = gamma / torch.sqrt(var + float(bn.eps))
        folded_w = w * scale.view(-1, 1, 1, 1)
        folded_b = (b - mean) * scale + beta
        folded.weight.copy_(folded_w.to(dtype=conv.weight.dtype))
        assert folded.bias is not None
        folded.bias.copy_(folded_b.to(dtype=conv.weight.dtype))
    return folded


def fold_batchnorm_linear(linear: nn.Linear, bn: nn.BatchNorm1d) -> nn.Linear:
    """Fold eval-mode BatchNorm1d exactly into a fresh Linear layer."""
    if bn.running_mean is None or bn.running_var is None:
        raise ValueError("BatchNorm1d requires running statistics for folding")
    folded = nn.Linear(linear.in_features, linear.out_features, bias=True)
    with torch.no_grad():
        w = linear.weight.detach().to(dtype=torch.float64)
        b = (
            linear.bias.detach().to(dtype=torch.float64)
            if linear.bias is not None
            else torch.zeros(linear.out_features, dtype=torch.float64, device=w.device)
        )
        mean = bn.running_mean.detach().to(dtype=torch.float64)
        var = bn.running_var.detach().to(dtype=torch.float64)
        gamma = (
            bn.weight.detach().to(dtype=torch.float64)
            if bn.weight is not None
            else torch.ones_like(mean)
        )
        beta = (
            bn.bias.detach().to(dtype=torch.float64)
            if bn.bias is not None
            else torch.zeros_like(mean)
        )
        scale = gamma / torch.sqrt(var + float(bn.eps))
        folded_w = w * scale.view(-1, 1)
        folded_b = (b - mean) * scale + beta
        folded.weight.copy_(folded_w.to(dtype=linear.weight.dtype))
        assert folded.bias is not None
        folded.bias.copy_(folded_b.to(dtype=linear.weight.dtype))
    return folded


class MicroClassifier(nn.Module):
    """Config-driven MCU student: static Conv/Pool/Linear trunk + typed heads."""

    def __init__(self, task_spec: TaskSpec, student_spec: StudentSpec) -> None:
        super().__init__()
        self.task_spec = task_spec
        self.student_spec = student_spec
        self.resolved = resolve_architecture(task_spec, student_spec)

        self.register_buffer("has_norm", torch.tensor(False, dtype=torch.bool))
        self.register_buffer(
            "input_mean", torch.zeros(task_spec.input_count, dtype=torch.float32)
        )
        self.register_buffer(
            "input_inv_std", torch.ones(task_spec.input_count, dtype=torch.float32)
        )

        spatial_blocks: list[nn.Module] = []
        for layer in self.resolved.layers[: self.resolved.spatial_layer_count]:
            if layer.op == "conv2d":
                spatial_blocks.append(_ConvBlock(layer))
            elif layer.op == "avgpool2d":
                spatial_blocks.append(_PoolBlock(layer))
            else:
                raise ValueError(f"unexpected spatial op: {layer.op}")
        self.spatial_blocks = nn.ModuleList(spatial_blocks)

        linear_blocks: list[nn.Module] = []
        linear_specs = self.resolved.layers[self.resolved.spatial_layer_count :]
        for idx, layer in enumerate(linear_specs):
            drop = student_spec.dropout if idx + 1 < len(linear_specs) else 0.0
            linear_blocks.append(_LinearBlock(layer, dropout=drop))
        self.linear_blocks = nn.ModuleList(linear_blocks)

        self.heads = nn.ModuleList(
            [
                nn.Linear(self.resolved.feature_count, head.logit_count, bias=True)
                for head in task_spec.heads
            ]
        )

    def set_input_normalization(
        self, mean: torch.Tensor, inv_std: torch.Tensor
    ) -> None:
        if mean.shape != (self.task_spec.input_count,) or inv_std.shape != (
            self.task_spec.input_count,
        ):
            raise ValueError("normalization stats must match task_spec.input_count")
        if not torch.isfinite(mean).all() or not torch.isfinite(inv_std).all():
            raise ValueError("normalization stats must be finite")
        if (inv_std <= 0).any():
            raise ValueError("input_inv_std must be strictly positive")
        with torch.no_grad():
            self.input_mean.copy_(mean.to(dtype=torch.float32))
            self.input_inv_std.copy_(inv_std.to(dtype=torch.float32))
            self.has_norm.fill_(True)

    def normalize_input(self, x: torch.Tensor) -> torch.Tensor:
        if x.ndim == 4 and self.task_spec.is_spatial and self.task_spec.aux_dim == 0:
            x = x.reshape(x.shape[0], self.task_spec.grid_count)
        if x.ndim != 2 or x.shape[1] != self.task_spec.input_count:
            raise ValueError(
                f"expected input shape (B, {self.task_spec.input_count}), got {tuple(x.shape)}"
            )
        if bool(self.has_norm.item()):
            return (x - self.input_mean) * self.input_inv_std
        return x

    def extract_features(self, x: torch.Tensor) -> torch.Tensor:
        normed = self.normalize_input(x)
        if self.task_spec.is_spatial:
            c, h, w = self.task_spec.input_shape
            grid = normed[:, : self.task_spec.grid_count].reshape(-1, c, h, w)
            cur = grid
            for block in self.spatial_blocks:
                cur = block(cur)
            feat = cur.flatten(start_dim=1)
            if self.task_spec.aux_dim > 0:
                aux = normed[:, self.task_spec.grid_count :]
                feat = torch.cat((feat, aux), dim=1)
        else:
            feat = normed

        for block in self.linear_blocks:
            feat = block(feat)
        return feat

    def forward(self, x: torch.Tensor) -> dict[str, torch.Tensor]:
        features = self.extract_features(x)
        return {
            head.name: layer(features)
            for head, layer in zip(self.task_spec.heads, self.heads, strict=True)
        }

    def predict_probabilities(
        self,
        x: torch.Tensor,
        *,
        temperatures: dict[str, float] | None = None,
    ) -> dict[str, torch.Tensor]:
        logits = self.forward(x)
        probs: dict[str, torch.Tensor] = {}
        for head in self.task_spec.heads:
            temp = 1.0 if temperatures is None else float(temperatures.get(head.name, 1.0))
            if not math.isfinite(temp) or temp <= 0.0:
                raise ValueError(f"temperature for head {head.name!r} must be finite and > 0")
            scaled = logits[head.name] / temp
            if head.answer_type == "noul":
                p_true = torch.sigmoid(scaled.squeeze(-1))
                probs[head.name] = torch.stack((1.0 - p_true, p_true), dim=-1)
            else:
                probs[head.name] = torch.softmax(scaled, dim=-1)
        return probs


def fold_student_batchnorm(model: MicroClassifier) -> MicroClassifier:
    """Return an eval-mode copy of model with all BatchNorm layers folded and dropout removed."""
    was_training = model.training
    model.eval()
    folded_spec = model.student_spec.without_bn_or_dropout()
    folded = MicroClassifier(model.task_spec, folded_spec)
    folded.eval()

    with torch.no_grad():
        folded.has_norm.copy_(model.has_norm)
        folded.input_mean.copy_(model.input_mean)
        folded.input_inv_std.copy_(model.input_inv_std)

        for src_block, dst_block in zip(
            model.spatial_blocks, folded.spatial_blocks, strict=True
        ):
            if isinstance(src_block, _ConvBlock) and isinstance(dst_block, _ConvBlock):
                if src_block.bn is not None:
                    merged = fold_batchnorm_conv2d(src_block.conv, src_block.bn)
                    dst_block.conv.weight.copy_(merged.weight)
                    assert dst_block.conv.bias is not None and merged.bias is not None
                    dst_block.conv.bias.copy_(merged.bias)
                else:
                    dst_block.conv.weight.copy_(src_block.conv.weight)
                    assert dst_block.conv.bias is not None and src_block.conv.bias is not None
                    dst_block.conv.bias.copy_(src_block.conv.bias)

        for src_block, dst_block in zip(
            model.linear_blocks, folded.linear_blocks, strict=True
        ):
            assert isinstance(src_block, _LinearBlock) and isinstance(dst_block, _LinearBlock)
            if src_block.bn is not None:
                merged = fold_batchnorm_linear(src_block.linear, src_block.bn)
                dst_block.linear.weight.copy_(merged.weight)
                assert dst_block.linear.bias is not None and merged.bias is not None
                dst_block.linear.bias.copy_(merged.bias)
            else:
                dst_block.linear.weight.copy_(src_block.linear.weight)
                assert dst_block.linear.bias is not None and src_block.linear.bias is not None
                dst_block.linear.bias.copy_(src_block.linear.bias)

        for src_head, dst_head in zip(model.heads, folded.heads, strict=True):
            assert isinstance(src_head, nn.Linear) and isinstance(dst_head, nn.Linear)
            dst_head.weight.copy_(src_head.weight)
            assert dst_head.bias is not None and src_head.bias is not None
            dst_head.bias.copy_(src_head.bias)

    if was_training:
        model.train()
    return folded


def fold_temperatures_into_heads(
    model: MicroClassifier,
    temperatures: dict[str, float],
) -> MicroClassifier:
    """Return an eval-mode copy with per-head scalar temperatures folded into head weights/biases."""
    folded = copy.deepcopy(model)
    folded.eval()
    with torch.no_grad():
        for head, layer in zip(folded.task_spec.heads, folded.heads, strict=True):
            assert isinstance(layer, nn.Linear)
            temp = float(temperatures.get(head.name, 1.0))
            if not math.isfinite(temp) or temp <= 0.0:
                raise ValueError(f"temperature for head {head.name!r} must be finite and > 0")
            w = layer.weight.detach().to(dtype=torch.float64) / temp
            layer.weight.copy_(w.to(dtype=layer.weight.dtype))
            assert layer.bias is not None
            b = layer.bias.detach().to(dtype=torch.float64) / temp
            layer.bias.copy_(b.to(dtype=layer.bias.dtype))
    return folded
