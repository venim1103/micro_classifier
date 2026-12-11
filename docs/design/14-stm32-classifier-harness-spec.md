## 14. Generic STM32 Cortex-M55 Classifier Harness Technical Specification (Slices 1–3)

Status: Proposed technical specification (2026-12-11); documentation only.
No trained student weights, C11 neural trunk implementation, ST Edge AI Core
execution, or physical STM32N6570-DK board measurement exists yet. All
qualification and command-admission flags remain `false`.

This document specifies **Slices 1–3** of the active roadmap in
[§12 Implementation Milestones](12-implementation-milestones.md):

1. **Slice 1 (`train/`):** Config-driven, MCU-friendly PyTorch student family,
   hard-label / soft-teacher training, BatchNorm folding, and validation
   temperature calibration.
2. **Slice 2 (`export/`):** Dual static INT8 export emitting both a
   self-contained C11 weight bundle (Cortex-M55 CPU) and a matching opset-13
   INT8 QDQ ONNX trunk (ST Edge AI Core / Neural-ART NPU).
3. **Slice 3 (`firmware/`):** Zero-HAL, zero-heap ISO C11 INT8 trunk executor
   (`firmware/include/micro_classifier_nn.h`,
   `firmware/micro_classifier_nn.c`), caller-owned workspace bounds, and the
   Neural-ART swap-in hook (`mc_nn_trunk_fn`).

---

### 14.1 System Boundary & Existing-Contract Alignment

```text
  [Host State Frame (92 B) + On-Module Sensor Inputs]
                       |
      M55: decode + validate + history ring (micro_classifier_{codec,history}.c)
                       |  validated float32 input vector (fixed static shape)
                       v
  +-----------------------------------------------------------------------+
  |  SWAPPABLE TRUNK BOUNDARY: mc_nn_trunk_fn(...)                        |
  |    * Backend A (Slice 3, now):   C11 INT8 CPU (micro_classifier_nn.c) |
  |    * Backend B (M1a/M1b, later): ST Neural-ART NPU (ll_aton wrapper)  |
  +-----------------------------------------------------------------------+
                       |  float32 feature vector (1..256 dims)
                       v
      M55: per-question dense heads (micro_classifier_heads.c, T folded)
           -> sigmoid / softmax (micro_classifier_math.c)
           -> confidence + rejection + CRC32 frame (micro_classifier_codec.c)
```

#### Alignment With Existing Zero-HAL C11 Contracts (Zero Regressions)

- `firmware/include/micro_classifier_heads.h`: `MC_V0_HEAD_MAX_FEATURES = 256`,
  `MC_V0_HEAD_MAX_OUTPUTS = 5`, `mc_v0_dense_head()`.
- `firmware/include/micro_classifier_math.h`: `mc_v0_sigmoid()`,
  `mc_v0_softmax()`.
- `firmware/include/micro_classifier_codec.h` &
  `firmware/micro_classifier_codec.c`:
  - `catalogue_version == 1` (`MC_V0_RULES_CATALOGUE_VERSION`, 3-question pilot,
    `answer_mask == 7`) currently requires `model_version == 0`
    (`MC_V0_RULES_MODEL_VERSION`) in `valid_decision_prefix()`.
  - `catalogue_version == 0` (`MC_V0_CATALOGUE_VERSION`, 4-question legacy,
    `answer_mask == 15`) requires `model_version != 0` on `OK`.
- `firmware/micro_classifier_assembly.c`: `mc_v0_assemble_decision()` is fixed
  to `MC_V0_ASSEMBLY_HEAD_COUNT = 4` and `answer_mask == 15`.

**Compatibility rule:** Keep `mc_v0_assemble_decision()`, `micro_classifier_rules.c`,
and all existing v0 protocol/wire tests untouched during Slices 1–3. Provide a
generic head-evaluation path inside `micro_classifier_nn.{h,c}` supporting
`1..MC_NN_MAX_HEADS` typed heads (`NOUL`, `CHOICE`, `SCORE`) directly over
`mc_v0_dense_head()`, `mc_v0_sigmoid()`, `mc_v0_softmax()`, and
`mc_v0_answer_confidence()`. When Slice 4 connects a trained 3-question rover
student to wire `catalogue_version == 1`, update the `model_version` gate for
`catalogue_version == 1` symmetrically in `interface/protocol.py` and
`firmware/micro_classifier_codec.c` (`model_version == 0` = rules,
`model_version >= 1` = trained student) as a separate, explicitly tested step.

---

### 14.2 Slice 1 — Supported Trunk Ops, Student Family & Training (`train/`)

#### Supported Trunk Operator Subset (V0)

Every operator in V0 maps 1:1 across PyTorch, ONNX opset-13 static QDQ
(`export/m1a.py`), the C11 Cortex-M55 CPU executor, and ST Edge AI Core 4.0.1
(`--st-neural-art`). LayerNorm, Attention, in-trunk Softmax, dynamic reshapes,
and custom ops are excluded from V0.

| Op Enum (`mc_nn_op_t`) | PyTorch Module | Layout / Constraints | Fused Activation |
| --- | --- | --- | --- |
| `MC_NN_OP_CONV2D` | `nn.Conv2d` (+ folded `BatchNorm2d`) | NCHW `(1, C, H, W)`, `k_h, k_w in {1, 3}`, `stride_h, stride_w in {1, 2}`, `pad_h, pad_w in {0, 1}`, `dilation = 1`, `groups = 1` (standard) or `groups = in_c` (depthwise) | `NONE` or `RELU` |
| `MC_NN_OP_AVGPOOL2D` | `nn.AvgPool2d` / `nn.AdaptiveAvgPool2d((1, 1))` | Fixed positive `k_h, k_w`, `stride_h, stride_w`, `pad = 0` (covers global average pooling) | `NONE` |
| `MC_NN_OP_LINEAR` | `nn.Linear` (+ folded `BatchNorm1d`) | Flattened 1D `[in_features]` -> `[out_features]` | `NONE` or `RELU` |

1D temporal convolutions over `[1, C, T, 1]` are represented as
`MC_NN_OP_CONV2D` with `k_w = 1` (matching `temporal_height` in
`export/m1a.py`).

#### Config-Driven Student Family (`train/models.py`)

A declarative `TaskSpec` + `StudentSpec` constructs any compact task module:

- **Input modes:**
  1. **Pure `mlp` (`spatial_layer_count == 0`, `aux_count == 0`):** Flat input
     vector `(input_count,)` processed by `MC_NN_OP_LINEAR` layers.
  2. **Pure `conv2d` (`aux_count == 0`, `spatial_layer_count == layer_count`):**
     2D spatial/temporal grid `(C, H, W)` processed by `CONV2D` / `AVGPOOL2D` /
     `LINEAR` layers.
  3. **Dual-branch `conv2d_mlp` (`aux_count > 0`, `0 < spatial_layer_count <= layer_count`):**
     2D grid `(C, H, W)` (`grid_count = C * H * W`) runs through layers
     `0 .. spatial_layer_count - 1`; the auxiliary vector
     `inputs[grid_count .. grid_count + aux_count - 1]` is then concatenated
     either:
     - as quantized `int8_t` using `(aux_scale, aux_zero_point)` right before
       post-fusion `MC_NN_OP_LINEAR` layer `spatial_layer_count`, or
     - as normalized `float32` directly into `features_out` when
       `spatial_layer_count == layer_count`.
- **Trunk feature output:** Fixed `float32` vector `features[F]` with
  `1 <= F <= 256` (`MC_V0_HEAD_MAX_FEATURES`).
- **Typed heads (`heads[]`):** Ordered list of `1..8` heads (`1..4` for wire
  v0), each with `(question_id, answer_type in {noul, choice, score}, option_count in 2..5)`:
  - `noul`: `1` linear logit -> `mc_v0_sigmoid()` -> `[false, true]`.
  - `choice` / `score`: `option_count` linear logits -> `mc_v0_softmax()`.

#### Training, Losses & Calibration (`train/trainer.py`)

- **BatchNorm folding:** Training-time `BatchNorm1d`/`BatchNorm2d` layers are
  mathematically folded into the preceding `Linear`/`Conv2d` weights and biases
  before quantization and export (`max |diff| < 1e-6` unit-tested).
- **Per-head supervision (hard labels or soft teacher distributions):**
  - **Hard labels** (`y in {0..K-1}`, `-1` masked): `BCEWithLogitsLoss` for
    `noul`, `CrossEntropyLoss` for `choice` and `score`.
  - **Soft teacher distributions** (`p_teacher in [0, 1]^K`, supporting future
    M3 distillation from open teachers): temperature-scaled KL divergence
    `T^2 * KL(softmax(z / T) || p_teacher)` plus optional Brier calibration
    term `lambda_brier * ||p - p_teacher||_2^2`.
- **Post-hoc validation calibration:** Fit one positive scalar temperature
  `T_q > 0` per head on the held-out validation split minimizing NLL. At export,
  fold `T_q` directly into head weights and biases (`W_q / T_q`, `b_q / T_q`)
  so runtime head execution requires zero extra parameters or math.
- **Required training artifacts:** Deterministic `split_manifest.json` (SHA-256
  of train/val/test IDs with zero overlap asserted), `metrics.json` (per-head
  accuracy, macro-F1, NLL, Brier score, and ECE before/after calibration), and
  `checkpoint.pt`.

---

### 14.3 Slice 2 — INT8 Quantization Scheme & Dual Export (`export/`)

Both export targets share the same signed INT8 convention used in
`export/m1a.py` (`QuantType.QInt8`, asymmetric activations, symmetric
per-channel weights, opset 13 QDQ):

#### Quantization Arithmetic (Reference Python == C11)

1. **Input normalization & quantization (`float32` -> `int8_t`):**
   - Optional affine normalization `(x - mean[i]) * inv_std[i]` in `float32`
     (skipped when `input_mean == NULL` and `input_inv_std == NULL`).
   - Asymmetric per-tensor signed INT8 with round-to-nearest-even (`rint`):
     ```text
     q = clamp(rint((double)x / (double)s_in) + z_in, -128, 127)
     ```
     with `s_in > 0` (`float`) and `z_in in [-128, 127]` (`int8_t`).
2. **Weights (`MC_NN_OP_CONV2D`, `MC_NN_OP_LINEAR`):**
   - Symmetric per-output-channel signed INT8: `w_q in [-127, 127]` (`int8_t`,
     zero-point fixed to `0`), per-channel scale
     `s_w[c_o] = max(|W[c_o]|) / 127.0` (`float`, floored at `1e-8f` for zero
     channels).
3. **Biases & `int32_t` accumulation:**
   - Quantized to `int32_t`: `b_q[c_o] = rint(b[c_o] / (s_in * s_w[c_o]))`.
   - Exact `int32_t` dot product:
     ```text
     acc = b_q[c_o] + sum_k ((int32_t)x_q[k] - (int32_t)z_in) * (int32_t)w_q[c_o, k]
     ```
   - Overflow safety: for V0 bounds (`K <= 256 * 9 = 2304`, `|x_q - z_in| <= 255`,
     `|w_q| <= 127`), `|sum| <= 7.46e7 << 2^31 - 1`.
4. **Requantization (`int32_t` -> `int8_t`) with fused ReLU:**
   - Precomputed per-output-channel effective multiplier
     `m[c_o] = (s_in * s_w[c_o]) / s_out` (`float`):
     ```text
     y_q = clamp(rint((double)acc * (double)m[c_o]) + z_out, q_min, 127)
     ```
     where `q_min = z_out` when `activation == MC_NN_ACT_RELU` (clamping
     negative real values to `0.0`), else `-128`.
   - `MC_NN_OP_AVGPOOL2D`: accumulates `(int32_t)x_q - (int32_t)in_zero_point`
     over window `N = k_h * k_w` and rescales via
     `clamp(rint(((double)acc / (double)N) * ((double)in_scale / (double)out_scale)) + out_zero_point, -128, 127)`.
5. **Trunk output dequantization & `float32` heads:**
   - Final trunk `int8_t[F]` dequantizes once:
     `features[i] = (float)(((int32_t)y_q[i] - (int32_t)feature_zero_point) * (double)feature_scale)`.
   - Temperature-folded head weights/biases remain `float32` and execute via
     `mc_v0_dense_head()` -> `mc_v0_sigmoid()` / `mc_v0_softmax()`.

#### Dual Export Artifacts (`export/harness_export.py`)

Given a calibrated checkpoint and calibration feeds, the exporter emits:

1. **`<model>_weights.h` / `<model>_weights.c`:** Static `const` C11 weight
   arrays and `mc_nn_model_desc` descriptor (zero heap, SHA-256 recorded).
2. **`<model>_trunk_int8.onnx`:** Static-shape opset-13 INT8 QDQ ONNX trunk
   (`QuantizeLinear`/`DequantizeLinear`, verified with `onnx.checker.check_model(full_check=True)`)
   plus a trained-trunk manifest (`"schema": "micro-classifier/trained-trunk/1"`)
   kept distinct from untrained `m1a` probe manifests.
3. **`<model>_golden.json`:** Seeded float PyTorch outputs, quantized Python
   reference activations/logits/probabilities, and expected wire frames for
   host C11 and QEMU Cortex-M55 parity checks.

---

### 14.4 Slice 3 — C11 Weight Descriptor ABI & Static Memory Bounds (`firmware/`)

Files: `firmware/include/micro_classifier_nn.h`,
`firmware/micro_classifier_nn.c`.

Compilation invariants (identical to all existing `firmware/*.c` modules):
strict ISO C11 (`-std=c11 -Wall -Wextra -Werror -pedantic -Wshadow`),
GCC `-fanalyzer` and Clang clean, `#error` on `__FAST_MATH__` or
`__FINITE_MATH_ONLY__`, IEEE-754 binary32/binary64 `_Static_assert`s, zero HAL,
zero heap allocation, zero mutable global state.

#### Descriptor ABI (`firmware/include/micro_classifier_nn.h`)

```c
#define MC_NN_ABI_VERSION          UINT16_C(1)
#define MC_NN_MAX_LAYERS           UINT32_C(16)
#define MC_NN_MAX_HEADS            UINT32_C(8)
#define MC_NN_MAX_FEATURES         MC_V0_HEAD_MAX_FEATURES /* 256 */
#define MC_NN_MAX_TENSOR_ELEMS     UINT32_C(4096)          /* 4 KiB ping + 4 KiB pong */
#define MC_NN_OK                   MC_V0_DECODE_OK

typedef enum {
    MC_NN_OP_CONV2D = 1,
    MC_NN_OP_AVGPOOL2D = 2,
    MC_NN_OP_LINEAR = 3
} mc_nn_op_t;

typedef enum {
    MC_NN_ACT_NONE = 0,
    MC_NN_ACT_RELU = 1
} mc_nn_act_t;

typedef struct {
    uint8_t op;            /* mc_nn_op_t */
    uint8_t activation;    /* mc_nn_act_t */
    uint16_t in_c, in_h, in_w;
    uint16_t out_c, out_h, out_w;
    uint8_t k_h, k_w;
    uint8_t stride_h, stride_w;
    uint8_t pad_h, pad_w;
    uint8_t groups;        /* 1 (standard) or in_c (depthwise); 0 for pool/linear */
    int8_t in_zero_point;
    int8_t out_zero_point;
    float in_scale;
    float out_scale;
    const int8_t *weights;          /* NULL for AVGPOOL2D */
    size_t weight_count;
    const int32_t *biases;          /* NULL for AVGPOOL2D */
    size_t bias_count;
    const float *out_multipliers;   /* [out_c]: (in_scale * w_scale[c]) / out_scale */
    size_t multiplier_count;
} mc_nn_layer_desc;

typedef struct {
    uint8_t question_id;
    uint8_t answer_type;   /* MC_V0_TYPE_{NOUL,CHOICE,SCORE} */
    uint8_t option_count;  /* 2..5 */
    uint8_t _pad;
    const float *weights;  /* [rows * feature_count], rows = (NOUL ? 1 : option_count) */
    size_t weight_count;
    const float *biases;   /* [rows] */
    size_t bias_count;
} mc_nn_head_desc;

typedef struct {
    uint16_t abi_version;         /* must equal MC_NN_ABI_VERSION */
    uint16_t model_version;       /* >= 1 */
    uint16_t catalogue_version;
    uint16_t input_count;         /* grid_count + aux_count */
    uint16_t grid_count;          /* trunk input floats (in_c * in_h * in_w; == input_count for mlp) */
    uint16_t aux_count;           /* 0 for single-branch; >0 for grid + aux concat */
    uint16_t feature_count;       /* 1..MC_NN_MAX_FEATURES */
    uint16_t layer_count;         /* 1..MC_NN_MAX_LAYERS */
    uint16_t spatial_layer_count; /* 0..layer_count; aux concatenated after this layer */
    uint16_t head_count;          /* 1..MC_NN_MAX_HEADS */
    int8_t input_zero_point;
    int8_t aux_zero_point;        /* used only when aux_count > 0 and spatial_layer_count < layer_count */
    int8_t feature_zero_point;
    uint8_t _pad;
    float input_scale;
    float aux_scale;              /* >0 when aux_count > 0 and spatial_layer_count < layer_count */
    float feature_scale;
    const float *input_mean;      /* optional [input_count], NULL = no normalization */
    const float *input_inv_std;   /* optional [input_count], NULL = no normalization */
    const mc_nn_layer_desc *layers;
    const mc_nn_head_desc *heads;
    size_t required_arena_bytes;  /* >= 2 * max_layer_elems (ping + pong) */
} mc_nn_model_desc;
```

#### Caller-Owned Workspace & Static Stack Bounds

```c
typedef struct {
    int8_t *arena;        /* caller-owned ping-pong buffer: >= required_arena_bytes */
    size_t arena_bytes;
    float *features;      /* caller-owned [feature_count] buffer */
    size_t feature_cap;
} mc_nn_workspace;
```

- **Ping-pong activation arena:** Layer `i` reads from `buf[i & 1]` and writes
  to `buf[(i + 1) & 1]` (each half sized `max_layer_elems <= MC_NN_MAX_TENSOR_ELEMS`).
  Worst-case caller scratch at the V0 ceiling is `8,192 B` arena + `1,024 B`
  features = **`9,216 B` (`9 KiB`)**.
- **Static stack bounds:**
  - `mc_nn_trunk_cpu()` allocates only scalar indices and `int32_t` accumulators
    on the stack (target static `.su` frame `<= 160 B`, zero dynamic stack).
  - `mc_nn_infer()` calls `mc_v0_dense_head()` (measured `2,128 B` `-O2` /
    `2,136 B` `-Os` on Cortex-M55 due to `double partials[257]`) and
    `mc_v0_sigmoid()`/`mc_v0_softmax()` (`112 B`), keeping total static
    call-chain stack under `2.6 KiB` excluding `libm`.
- **Fail-closed validation (`mc_nn_validate_model()`):** Checks ABI version,
  non-null pointers, `1 <= layer_count <= MC_NN_MAX_LAYERS`,
  `1 <= head_count <= MC_NN_MAX_HEADS`, exact shape continuity across layers
  (including `aux_count` injection at `spatial_layer_count`), finite positive
  scales, `arena_bytes >= required_arena_bytes`, and finite input values before
  writing to `answers_out`. Any rejection leaves caller outputs untouched.

---

### 14.5 Neural-ART NPU Swap-In Hook

Trunk inference is abstracted behind a single function pointer so the Cortex-M55
CPU backend and a future ST Neural-ART NPU backend share identical validation,
head evaluation, confidence computation, rejection, and wire encoding:

```c
typedef mc_v0_result (*mc_nn_trunk_fn)(
    const void *trunk_ctx,      /* const mc_nn_model_desc* (CPU) or ll_aton handle (NPU) */
    const float *inputs,        /* validated float32 inputs [input_count] */
    size_t input_count,
    mc_nn_workspace *ws,        /* caller-owned ping-pong arena + feature buffer */
    float *features_out,        /* [model->feature_count] */
    size_t feature_cap);

mc_v0_result mc_nn_validate_model(const mc_nn_model_desc *model);

/* Built-in portable ISO C11 Cortex-M55 CPU trunk backend: */
mc_v0_result mc_nn_trunk_cpu(const void *trunk_ctx, const float *inputs,
                             size_t input_count, mc_nn_workspace *ws,
                             float *features_out, size_t feature_cap);

/* Backend-agnostic inference + typed-head evaluation: */
mc_v0_result mc_nn_infer(const mc_nn_model_desc *model,
                         mc_nn_trunk_fn trunk_fn,   /* NULL -> mc_nn_trunk_cpu */
                         const void *trunk_ctx,     /* NULL -> model */
                         const float *inputs,
                         size_t input_count,
                         mc_nn_workspace *ws,
                         mc_v0_answer *answers_out,
                         size_t answer_cap);
```

Once ST Edge AI Core 4.0.1 compiles `<model>_trunk_int8.onnx` into a Neural-ART
C runtime (`LL_ATON_RT_Main`), NPU offload is a thin board-level implementation
of `mc_nn_trunk_fn`: normalize/quantize `inputs` into the NPU input buffer,
run `LL_ATON_RT_Main()`, and dequantize the NPU output tensor into
`features_out`. No downstream head, math, confidence, or wire code changes.

---

### 14.6 CI-Enforced Verification & Parity Matrix

| Slice | Test Suite / CI Gate | Required Checks |
| --- | --- | --- |
| **Slice 1** | `tests/test_train_harness.py` | MLP and Conv2D+MLP convergence on synthetic tasks (hard labels + soft teacher distributions); zero split overlap; BatchNorm folding exactness (`max |diff| < 1e-6`); temperature-folding logit identity (`< 1e-6`). |
| **Slice 2** | `tests/test_harness_export.py` | Dual C11 weight bundle + static opset-13 QDQ ONNX export; `onnx.checker.check_model(full_check=True)`; static positive shapes; `QuantizeLinear`/`DequantizeLinear` presence; quantized Python reference vs float PyTorch error bounds. |
| **Slice 3** | `tests/test_nn_c_parity.py`, `interface/native_verify.py`, `interface/build_audit.py`, `firmware/qemu/test_m55_runner.c` | Register `micro_classifier_nn.{h,c}` in `native_verify.py` (`SOURCES`/`HEADERS`) so CI automatically runs GCC `-fanalyzer`, Clang `-Wshadow -pedantic -Werror`, host + Cortex-M55 `-O0/-O2/-Os` `.text`/`.rodata`/`.su` audits (zero dynamic stack), and QEMU `mps3-an547` (`-O2`/`-Os`). Exact `0`-LSB parity on quantized `int8_t` trunk activations and `<= 1e-6` parity on dequantized features/probabilities/wire frames across Python, host C11, and QEMU Cortex-M55, plus full negative/atomicity guards (NULL, short arena, bad ABI, NaN input). |
