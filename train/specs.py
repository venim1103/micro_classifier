"""Declarative task and STM32-friendly student specifications (DESIGN.md §14)."""

import math
from dataclasses import dataclass
from typing import Any

NN_MAX_LAYERS = 16
NN_MAX_HEADS = 8
NN_MAX_FEATURES = 256
NN_MAX_OUTPUTS = 5
NN_MAX_TENSOR_ELEMS = 4096
ANSWER_TYPES = ("noul", "choice", "score")
TRUNK_TYPES = ("mlp", "conv2d", "conv2d_mlp")
ACTIVATIONS = ("none", "relu")


def _require_pos_int(value: Any, name: str) -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _require_nonneg_int(value: Any, name: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


def _require_pair(value: Any, name: str, allowed: tuple[int, ...] | None = None) -> tuple[int, int]:
    if isinstance(value, list):
        value = tuple(value)
    if not isinstance(value, tuple) or len(value) != 2:
        raise ValueError(f"{name} must be a 2-tuple of integers")
    a, b = value
    if type(a) is not int or type(b) is not int:
        raise ValueError(f"{name} entries must be integers")
    if allowed is not None and (a not in allowed or b not in allowed):
        raise ValueError(f"{name} entries must be in {allowed}")
    return (a, b)


@dataclass(frozen=True)
class HeadSpec:
    """One typed decision head matching firmware/include/micro_classifier_protocol.h."""

    question_id: int
    name: str
    answer_type: str
    options: tuple[str, ...]

    def __post_init__(self) -> None:
        if type(self.question_id) is not int or not (1 <= self.question_id <= 255):
            raise ValueError("question_id must be an integer in [1, 255]")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("head name must be a non-empty string")
        if self.answer_type not in ANSWER_TYPES:
            raise ValueError(f"answer_type must be one of {ANSWER_TYPES}")
        opts = tuple(self.options)
        object.__setattr__(self, "options", opts)
        if not (2 <= len(opts) <= NN_MAX_OUTPUTS):
            raise ValueError(f"option count must be in [2, {NN_MAX_OUTPUTS}]")
        if self.answer_type == "noul" and len(opts) != 2:
            raise ValueError("noul head requires exactly 2 options")
        if any(not isinstance(o, str) or not o.strip() for o in opts):
            raise ValueError("all options must be non-empty strings")
        if len(set(opts)) != len(opts):
            raise ValueError("head options must be unique")

    @property
    def option_count(self) -> int:
        return len(self.options)

    @property
    def logit_count(self) -> int:
        return 1 if self.answer_type == "noul" else len(self.options)

    def to_dict(self) -> dict[str, Any]:
        return {
            "question_id": self.question_id,
            "name": self.name,
            "answer_type": self.answer_type,
            "options": list(self.options),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "HeadSpec":
        return cls(
            question_id=int(data["question_id"]),
            name=str(data["name"]),
            answer_type=str(data["answer_type"]),
            options=tuple(data["options"]),
        )


@dataclass(frozen=True)
class TaskSpec:
    """Declarative input shape and typed question catalogue for a task module."""

    name: str
    input_shape: tuple[int, ...]
    heads: tuple[HeadSpec, ...]
    aux_dim: int = 0
    catalogue_version: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("task name must be a non-empty string")
        shape = tuple(self.input_shape)
        object.__setattr__(self, "input_shape", shape)
        if len(shape) not in (1, 3):
            raise ValueError("input_shape must be 1D (F,) or 3D NCHW (C, H, W)")
        for dim in shape:
            _require_pos_int(dim, "input_shape dimension")
        _require_nonneg_int(self.aux_dim, "aux_dim")
        if len(shape) == 1 and self.aux_dim != 0:
            raise ValueError("aux_dim must be 0 when input_shape is 1D")
        if type(self.catalogue_version) is not int or not (0 <= self.catalogue_version <= 0xFFFF):
            raise ValueError("catalogue_version must fit uint16")
        heads = tuple(self.heads)
        object.__setattr__(self, "heads", heads)
        if not (1 <= len(heads) <= NN_MAX_HEADS):
            raise ValueError(f"head count must be in [1, {NN_MAX_HEADS}]")
        if any(not isinstance(h, HeadSpec) for h in heads):
            raise ValueError("heads must contain HeadSpec instances")
        if len({h.question_id for h in heads}) != len(heads):
            raise ValueError("head question_id values must be unique")
        if len({h.name for h in heads}) != len(heads):
            raise ValueError("head names must be unique")
        if self.grid_count > NN_MAX_TENSOR_ELEMS:
            raise ValueError(
                f"grid_count ({self.grid_count}) exceeds NN_MAX_TENSOR_ELEMS ({NN_MAX_TENSOR_ELEMS})"
            )

    @property
    def is_spatial(self) -> bool:
        return len(self.input_shape) == 3

    @property
    def grid_count(self) -> int:
        return int(math.prod(self.input_shape))

    @property
    def input_count(self) -> int:
        return self.grid_count + self.aux_dim

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "input_shape": list(self.input_shape),
            "aux_dim": self.aux_dim,
            "catalogue_version": self.catalogue_version,
            "heads": [h.to_dict() for h in self.heads],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskSpec":
        return cls(
            name=str(data["name"]),
            input_shape=tuple(int(d) for d in data["input_shape"]),
            aux_dim=int(data.get("aux_dim", 0)),
            catalogue_version=int(data.get("catalogue_version", 1)),
            heads=tuple(HeadSpec.from_dict(h) for h in data["heads"]),
        )


@dataclass(frozen=True)
class ConvLayerSpec:
    """V0 Neural-ART + C11 compatible 2D convolution block."""

    out_channels: int
    kernel_size: tuple[int, int] = (3, 3)
    stride: tuple[int, int] = (1, 1)
    padding: tuple[int, int] = (1, 1)
    groups: int = 1
    activation: str = "relu"
    batch_norm: bool = False

    def __post_init__(self) -> None:
        _require_pos_int(self.out_channels, "out_channels")
        object.__setattr__(
            self, "kernel_size", _require_pair(self.kernel_size, "kernel_size", (1, 3))
        )
        object.__setattr__(self, "stride", _require_pair(self.stride, "stride", (1, 2)))
        object.__setattr__(self, "padding", _require_pair(self.padding, "padding", (0, 1)))
        _require_pos_int(self.groups, "groups")
        if self.activation not in ACTIVATIONS:
            raise ValueError(f"activation must be one of {ACTIVATIONS}")
        if type(self.batch_norm) is not bool:
            raise ValueError("batch_norm must be boolean")

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": "conv2d",
            "out_channels": self.out_channels,
            "kernel_size": list(self.kernel_size),
            "stride": list(self.stride),
            "padding": list(self.padding),
            "groups": self.groups,
            "activation": self.activation,
            "batch_norm": self.batch_norm,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ConvLayerSpec":
        return cls(
            out_channels=int(data["out_channels"]),
            kernel_size=tuple(int(v) for v in data["kernel_size"]),
            stride=tuple(int(v) for v in data["stride"]),
            padding=tuple(int(v) for v in data["padding"]),
            groups=int(data.get("groups", 1)),
            activation=str(data.get("activation", "relu")),
            batch_norm=bool(data.get("batch_norm", False)),
        )


@dataclass(frozen=True)
class PoolLayerSpec:
    """V0 static 2D average pooling block (fixed kernel/stride or global)."""

    kernel_size: tuple[int, int] | None = None
    stride: tuple[int, int] | None = None
    global_pool: bool = False

    def __post_init__(self) -> None:
        if type(self.global_pool) is not bool:
            raise ValueError("global_pool must be boolean")
        if self.global_pool:
            if self.kernel_size is not None or self.stride is not None:
                raise ValueError("global_pool=True must not specify kernel_size or stride")
            return
        if self.kernel_size is None:
            raise ValueError("kernel_size is required when global_pool=False")
        k = _require_pair(self.kernel_size, "kernel_size")
        if k[0] < 1 or k[1] < 1:
            raise ValueError("pool kernel_size dimensions must be positive")
        object.__setattr__(self, "kernel_size", k)
        if self.stride is None:
            object.__setattr__(self, "stride", k)
        else:
            s = _require_pair(self.stride, "stride")
            if s[0] < 1 or s[1] < 1:
                raise ValueError("pool stride dimensions must be positive")
            object.__setattr__(self, "stride", s)

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": "avgpool2d",
            "kernel_size": list(self.kernel_size) if self.kernel_size is not None else None,
            "stride": list(self.stride) if self.stride is not None else None,
            "global_pool": self.global_pool,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PoolLayerSpec":
        if data.get("global_pool", False):
            return cls(global_pool=True)
        ks = tuple(int(v) for v in data["kernel_size"])
        st = tuple(int(v) for v in data["stride"]) if data.get("stride") is not None else None
        return cls(kernel_size=ks, stride=st, global_pool=False)


@dataclass(frozen=True)
class LinearLayerSpec:
    """V0 Neural-ART + C11 compatible dense trunk layer."""

    out_features: int
    activation: str = "relu"
    batch_norm: bool = False

    def __post_init__(self) -> None:
        _require_pos_int(self.out_features, "out_features")
        if self.activation not in ACTIVATIONS:
            raise ValueError(f"activation must be one of {ACTIVATIONS}")
        if type(self.batch_norm) is not bool:
            raise ValueError("batch_norm must be boolean")

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": "linear",
            "out_features": self.out_features,
            "activation": self.activation,
            "batch_norm": self.batch_norm,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "LinearLayerSpec":
        return cls(
            out_features=int(data["out_features"]),
            activation=str(data.get("activation", "relu")),
            batch_norm=bool(data.get("batch_norm", False)),
        )


SpatialSpec = ConvLayerSpec | PoolLayerSpec


@dataclass(frozen=True)
class StudentSpec:
    """Config-driven student trunk specification."""

    trunk_type: str
    spatial_layers: tuple[SpatialSpec, ...] = ()
    linear_layers: tuple[LinearLayerSpec, ...] = ()
    dropout: float = 0.0
    model_version: int = 1

    def __post_init__(self) -> None:
        if self.trunk_type not in TRUNK_TYPES:
            raise ValueError(f"trunk_type must be one of {TRUNK_TYPES}")
        spatial = tuple(self.spatial_layers)
        linear = tuple(self.linear_layers)
        object.__setattr__(self, "spatial_layers", spatial)
        object.__setattr__(self, "linear_layers", linear)
        if any(not isinstance(layer, (ConvLayerSpec, PoolLayerSpec)) for layer in spatial):
            raise ValueError("spatial_layers must contain ConvLayerSpec or PoolLayerSpec")
        if any(not isinstance(layer, LinearLayerSpec) for layer in linear):
            raise ValueError("linear_layers must contain LinearLayerSpec")
        total = len(spatial) + len(linear)
        if not (1 <= total <= NN_MAX_LAYERS):
            raise ValueError(f"total trunk layers must be in [1, {NN_MAX_LAYERS}]")
        if not math.isfinite(self.dropout) or not (0.0 <= self.dropout < 1.0):
            raise ValueError("dropout must be finite and in [0, 1)")
        if type(self.model_version) is not int or not (1 <= self.model_version <= 0xFFFF):
            raise ValueError("model_version must be an integer in [1, 65535]")

    @classmethod
    def mlp(
        cls,
        hidden_dims: tuple[int, ...],
        *,
        batch_norm: bool = False,
        dropout: float = 0.0,
        final_activation: str = "relu",
        model_version: int = 1,
    ) -> "StudentSpec":
        if not hidden_dims:
            raise ValueError("mlp requires at least one hidden dimension")
        layers = tuple(
            LinearLayerSpec(
                out_features=dim,
                activation=final_activation if idx == len(hidden_dims) - 1 else "relu",
                batch_norm=batch_norm,
            )
            for idx, dim in enumerate(hidden_dims)
        )
        return cls(
            trunk_type="mlp",
            linear_layers=layers,
            dropout=dropout,
            model_version=model_version,
        )

    @classmethod
    def conv2d_mlp(
        cls,
        spatial_layers: tuple[SpatialSpec, ...],
        linear_layers: tuple[LinearLayerSpec, ...] = (),
        *,
        has_aux: bool = True,
        dropout: float = 0.0,
        model_version: int = 1,
    ) -> "StudentSpec":
        return cls(
            trunk_type="conv2d_mlp" if has_aux else "conv2d",
            spatial_layers=spatial_layers,
            linear_layers=linear_layers,
            dropout=dropout,
            model_version=model_version,
        )

    def without_bn_or_dropout(self) -> "StudentSpec":
        folded_spatial = tuple(
            ConvLayerSpec(
                out_channels=layer.out_channels,
                kernel_size=layer.kernel_size,
                stride=layer.stride,
                padding=layer.padding,
                groups=layer.groups,
                activation=layer.activation,
                batch_norm=False,
            )
            if isinstance(layer, ConvLayerSpec)
            else layer
            for layer in self.spatial_layers
        )
        folded_linear = tuple(
            LinearLayerSpec(
                out_features=layer.out_features,
                activation=layer.activation,
                batch_norm=False,
            )
            for layer in self.linear_layers
        )
        return StudentSpec(
            trunk_type=self.trunk_type,
            spatial_layers=folded_spatial,
            linear_layers=folded_linear,
            dropout=0.0,
            model_version=self.model_version,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "trunk_type": self.trunk_type,
            "spatial_layers": [layer.to_dict() for layer in self.spatial_layers],
            "linear_layers": [layer.to_dict() for layer in self.linear_layers],
            "dropout": self.dropout,
            "model_version": self.model_version,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "StudentSpec":
        spatial: list[SpatialSpec] = []
        for item in data.get("spatial_layers", []):
            op = item["op"]
            if op == "conv2d":
                spatial.append(ConvLayerSpec.from_dict(item))
            elif op == "avgpool2d":
                spatial.append(PoolLayerSpec.from_dict(item))
            else:
                raise ValueError(f"unsupported spatial op: {op}")
        linear = [LinearLayerSpec.from_dict(item) for item in data.get("linear_layers", [])]
        return cls(
            trunk_type=str(data["trunk_type"]),
            spatial_layers=tuple(spatial),
            linear_layers=tuple(linear),
            dropout=float(data.get("dropout", 0.0)),
            model_version=int(data.get("model_version", 1)),
        )


@dataclass(frozen=True)
class ResolvedLayer:
    """Resolved static tensor shapes and parameters for one trunk layer."""

    op: str
    activation: str
    in_c: int
    in_h: int
    in_w: int
    out_c: int
    out_h: int
    out_w: int
    k_h: int = 0
    k_w: int = 0
    stride_h: int = 0
    stride_w: int = 0
    pad_h: int = 0
    pad_w: int = 0
    groups: int = 0
    batch_norm: bool = False

    @property
    def in_elems(self) -> int:
        return self.in_c * self.in_h * self.in_w

    @property
    def out_elems(self) -> int:
        return self.out_c * self.out_h * self.out_w


@dataclass(frozen=True)
class ResolvedArchitecture:
    """Validated static shapes and STM32 arena requirements for (TaskSpec, StudentSpec)."""

    layers: tuple[ResolvedLayer, ...]
    spatial_layer_count: int
    spatial_out_features: int
    feature_count: int
    max_tensor_elems: int
    required_arena_bytes: int


def resolve_architecture(task: TaskSpec, student: StudentSpec) -> ResolvedArchitecture:
    """Validate (TaskSpec, StudentSpec) against DESIGN.md §14 V0 STM32 bounds."""
    if not isinstance(task, TaskSpec) or not isinstance(student, StudentSpec):
        raise TypeError("resolve_architecture requires TaskSpec and StudentSpec")

    if student.trunk_type == "mlp":
        if task.is_spatial or task.aux_dim != 0:
            raise ValueError("mlp trunk requires 1D input_shape and aux_dim == 0")
        if student.spatial_layers:
            raise ValueError("mlp trunk must not define spatial_layers")
        if not student.linear_layers:
            raise ValueError("mlp trunk requires at least one linear layer")
    elif student.trunk_type == "conv2d":
        if not task.is_spatial or task.aux_dim != 0:
            raise ValueError("conv2d trunk requires 3D input_shape and aux_dim == 0")
        if not student.spatial_layers:
            raise ValueError("conv2d trunk requires at least one spatial layer")
    else:  # conv2d_mlp
        if not task.is_spatial or task.aux_dim <= 0:
            raise ValueError("conv2d_mlp trunk requires 3D input_shape and aux_dim > 0")
        if not student.spatial_layers:
            raise ValueError("conv2d_mlp trunk requires at least one spatial layer")

    resolved: list[ResolvedLayer] = []
    max_elems = task.grid_count

    if task.is_spatial:
        cur_c, cur_h, cur_w = task.input_shape
        for layer in student.spatial_layers:
            if isinstance(layer, ConvLayerSpec):
                if layer.groups not in (1, cur_c):
                    raise ValueError(
                        f"conv2d groups ({layer.groups}) must be 1 or in_c ({cur_c})"
                    )
                if layer.groups == cur_c and layer.out_channels != cur_c:
                    raise ValueError(
                        "depthwise conv2d (groups == in_c) requires out_channels == in_c"
                    )
                kh, kw = layer.kernel_size
                sh, sw = layer.stride
                ph, pw = layer.padding
                out_h = (cur_h + 2 * ph - kh) // sh + 1
                out_w = (cur_w + 2 * pw - kw) // sw + 1
                if out_h < 1 or out_w < 1:
                    raise ValueError("conv2d output spatial dimension became non-positive")
                out_elems = layer.out_channels * out_h * out_w
                if out_elems > NN_MAX_TENSOR_ELEMS:
                    raise ValueError(
                        f"conv2d output elements ({out_elems}) exceed {NN_MAX_TENSOR_ELEMS}"
                    )
                resolved.append(
                    ResolvedLayer(
                        op="conv2d",
                        activation=layer.activation,
                        in_c=cur_c,
                        in_h=cur_h,
                        in_w=cur_w,
                        out_c=layer.out_channels,
                        out_h=out_h,
                        out_w=out_w,
                        k_h=kh,
                        k_w=kw,
                        stride_h=sh,
                        stride_w=sw,
                        pad_h=ph,
                        pad_w=pw,
                        groups=layer.groups,
                        batch_norm=layer.batch_norm,
                    )
                )
                cur_c, cur_h, cur_w = layer.out_channels, out_h, out_w
                max_elems = max(max_elems, out_elems)
            else:
                if layer.global_pool:
                    kh, kw = cur_h, cur_w
                    sh, sw = cur_h, cur_w
                else:
                    assert layer.kernel_size is not None and layer.stride is not None
                    kh, kw = layer.kernel_size
                    sh, sw = layer.stride
                if kh > cur_h or kw > cur_w:
                    raise ValueError(
                        f"avgpool2d kernel ({kh}, {kw}) exceeds input ({cur_h}, {cur_w})"
                    )
                out_h = (cur_h - kh) // sh + 1
                out_w = (cur_w - kw) // sw + 1
                if out_h < 1 or out_w < 1:
                    raise ValueError("avgpool2d output spatial dimension became non-positive")
                out_elems = cur_c * out_h * out_w
                if out_elems > NN_MAX_TENSOR_ELEMS:
                    raise ValueError(
                        f"avgpool2d output elements ({out_elems}) exceed {NN_MAX_TENSOR_ELEMS}"
                    )
                resolved.append(
                    ResolvedLayer(
                        op="avgpool2d",
                        activation="none",
                        in_c=cur_c,
                        in_h=cur_h,
                        in_w=cur_w,
                        out_c=cur_c,
                        out_h=out_h,
                        out_w=out_w,
                        k_h=kh,
                        k_w=kw,
                        stride_h=sh,
                        stride_w=sw,
                    )
                )
                cur_h, cur_w = out_h, out_w
                max_elems = max(max_elems, out_elems)
        spatial_out = cur_c * cur_h * cur_w
        cur_features = spatial_out + task.aux_dim
    else:
        spatial_out = 0
        cur_features = task.input_shape[0]

    if cur_features > NN_MAX_TENSOR_ELEMS:
        raise ValueError(
            f"flattened/fused trunk features ({cur_features}) exceed {NN_MAX_TENSOR_ELEMS}"
        )
    max_elems = max(max_elems, cur_features)

    for layer in student.linear_layers:
        if layer.out_features > NN_MAX_TENSOR_ELEMS:
            raise ValueError(
                f"linear out_features ({layer.out_features}) exceed {NN_MAX_TENSOR_ELEMS}"
            )
        resolved.append(
            ResolvedLayer(
                op="linear",
                activation=layer.activation,
                in_c=cur_features,
                in_h=1,
                in_w=1,
                out_c=layer.out_features,
                out_h=1,
                out_w=1,
                batch_norm=layer.batch_norm,
            )
        )
        cur_features = layer.out_features
        max_elems = max(max_elems, cur_features)

    if not (1 <= cur_features <= NN_MAX_FEATURES):
        raise ValueError(
            f"final trunk feature_count ({cur_features}) must be in [1, {NN_MAX_FEATURES}]"
        )
    if not (1 <= len(resolved) <= NN_MAX_LAYERS):
        raise ValueError(f"resolved layer count ({len(resolved)}) must be in [1, {NN_MAX_LAYERS}]")

    return ResolvedArchitecture(
        layers=tuple(resolved),
        spatial_layer_count=len(student.spatial_layers),
        spatial_out_features=spatial_out,
        feature_count=cur_features,
        max_tensor_elems=max_elems,
        required_arena_bytes=2 * max_elems,
    )
