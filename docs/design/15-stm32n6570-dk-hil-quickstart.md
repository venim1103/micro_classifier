## 15. STM32N6570-DK Bring-Up & HIL Quickstart

> **Status:** Prospective bring-up scaffold verified only on host C11 loopback,
> mocked `pyserial`, and Cortex-M55 QEMU `mps3-an547` (`e9e9622`). No physical
> STM32N6570-DK board run, ST Edge AI Core 4.0.1 NPU compilation, or Q0-Q4
> qualification exists yet.

### 15.1 Prerequisites & Pinning Rules

| Item | Requirement |
| --- | --- |
| **Board** | STM32N6570-DK (`STM32N657` Cortex-M55 + Neural-ART NPU). STM32N6 has **no internal user flash**; debugger-loaded SRAM runs are development-only ([§3](03-verified-hardware-and-compiler-constraints.md)). |
| **Clocks** | Budget latency at nominal clocks (**600 MHz CPU / 800 MHz NPU**); treat 800 MHz / 1 GHz overdrive (`VDDCORE 0.9 V`) as a separate measurement. Keep NPU and NPU SRAMs clocked in `WFE` if using asynchronous NPU mode. |
| **ST Toolchain (NPU path)** | Pinned ST Edge AI Core 4.0.1 + matching `LL_ATON`/STAI runtime placed under `.devcontainer/tools` (mounted at `/opt/st-tools`). Never mix generated code and `ll_aton` libraries across versions. |
| **Compiler flags** | ISO C11, hard-float Cortex-M55 (`-mcpu=cortex-m55 -mthumb -mfloat-abi=hard -mfpu=auto -std=c11 -O2` or `-Os`). **Do not pass `-ffast-math` or `-ffinite-math-only`** — `micro_classifier_{codec,math,heads,nn,hil}.c` enforce `#error` guards. |

---

### 15.2 Step 1 — Export a Model Bundle (C11 CPU + ONNX QDQ)

Generate both the C11 weight bundle (`rover_demo_v1_weights.{h,c}`) and the
static opset-13 INT8 QDQ trunk (`rover_demo_v1_trunk_int8.onnx`):

```sh
python -m train.rover_demo --output /tmp/rover_demo_bundle --epochs 40 --seed 20261212
```

Required firmware C sources to compile into the STM32CubeN6 project (zero HAL,
zero heap, zero dynamic stack):

- `firmware/micro_classifier_codec.c`
- `firmware/micro_classifier_math.c`
- `firmware/micro_classifier_heads.c`
- `firmware/micro_classifier_nn.c`
- `firmware/micro_classifier_hil.c`
- `/tmp/rover_demo_bundle/export/rover_demo_v1_weights.c` (provides `rover_demo_v1_model_desc`)
- Include paths: `-Ifirmware/include -I/tmp/rover_demo_bundle/export`

---

### 15.3 Step 2 — Wire UART/USB RX/TX into `micro_classifier_hil.h`

All memory (`arena`, `features`, `inputs`, `mc_hil_runner`) is **caller-owned
static RAM** with zero `malloc`. Start on **Cortex-M55 CPU** (`trunk_fn = NULL`,
`trunk_ctx = NULL`) first to validate UART framing and `0`-LSB parity before
enabling the NPU.

```c
#include "micro_classifier_hil.h"
#include "rover_demo_v1_weights.h"

/* Static caller-owned buffers sized from rover_demo_v1_model_desc. */
static int8_t  g_arena[2048];   /* >= rover_demo_v1_model_desc.required_arena_bytes */
static float   g_features[32];  /* >= rover_demo_v1_model_desc.feature_count        */
static float   g_inputs[132];   /* >= rover_demo_v1_model_desc.input_count          */
static mc_hil_runner g_hil;

/* 1. Build model inputs[132] from decoded host State + on-module ToF sensor.
 *    Return MC_V0_STATUS_OK to run inference, or MC_V0_STATUS_REJECT_STALE_INPUT /
 *    MC_V0_STATUS_REJECT_OUT_OF_DOMAIN / MC_V0_STATUS_FAULT to emit a 36 B reject frame. */
static uint16_t board_build_features(const void *ctx, const mc_v0_state *state,
                                     float *inputs_out, size_t input_count) {
    (void)ctx;
    if (input_count != 132u || (state->validity & 7u) != 7u) {
        return MC_V0_STATUS_REJECT_OUT_OF_DOMAIN;
    }
    /* TODO(board): fill inputs_out[0..63] (clipped range / max_range) and
     * inputs_out[64..127] (0.0f/1.0f valid mask) from local ToF sensor, or
     * return MC_V0_STATUS_REJECT_STALE_INPUT if the sample age exceeds budget. */
    inputs_out[128] = state->velocity_m_s[0];
    inputs_out[129] = state->angular_velocity_rad_s[2];
    inputs_out[130] = state->goal_m[0];
    inputs_out[131] = state->goal_m[1];
    return MC_V0_STATUS_OK;
}

/* 2. Optional monotonic microsecond clock for Decision.latency_us (e.g. DWT/TIM). */
static uint32_t board_clock_us(const void *ctx) {
    (void)ctx;
    return 0u; /* TODO(board): return monotonic timer in microseconds */
}

/* 3. Transmit a complete 36 B / 100 B / 128 B CRC32 Decision frame over UART/USB. */
static mc_v0_result board_tx_frame(void *tx_ctx, const uint8_t *frame, size_t len) {
    (void)tx_ctx;
    /* TODO(board): blocking or DMA-safe UART/USB-CDC write of frame[0..len-1].
     * Return MC_HIL_OK on complete TX, or MC_V0_ERROR_LENGTH on TX failure. */
    (void)frame;
    (void)len;
    return MC_HIL_OK;
}

void app_hil_init(void *uart_handle) {
    const mc_hil_config cfg = {
        .model       = &rover_demo_v1_model_desc,
        .trunk_fn    = NULL,                 /* NULL -> C11 CPU mc_nn_trunk_cpu */
        .trunk_ctx   = NULL,
        .feature_fn  = board_build_features,
        .feature_ctx = NULL,
        .clock_fn    = board_clock_us,
        .clock_ctx   = NULL,
        .tx_fn       = board_tx_frame,
        .tx_ctx      = uart_handle,
        .workspace   = { g_arena, sizeof(g_arena), g_features, 32u },
        .input_buf   = g_inputs,
        .input_cap   = 132u,
    };
    if (mc_hil_init(&g_hil, &cfg) != MC_HIL_OK) {
        /* Fail closed: halt or signal configuration fault. */
    }
}

/* Call from main loop (NOT inside an ISR) as bytes arrive from UART/USB RX ring. */
void app_hil_poll_rx(const uint8_t *rx_chunk, size_t rx_len) {
    (void)mc_hil_feed(&g_hil, rx_chunk, rx_len);
}
```

Integration rules:

- Do not call `mc_hil_feed()` inside a UART/USB ISR; push RX bytes into a ring
  buffer in the ISR and drain them in the main thread (measured Cortex-M55
  static stack at `-O2`: `312 B` in `mc_hil_step_state.part.0` + `2,512 B`
  deepest NN/heads chain excluding `libm`).
- Leading link noise is resynchronized by `mc_v0_stream_feed()`; echoed
  `Decision` frames on RX are ignored automatically.

---

### 15.4 Step 3 — Swap in an ST Edge AI Core `ll_aton` NPU Trunk Callback

1. **Compile the exported QDQ trunk** with the internal-memories-only profile
   ([§3](03-verified-hardware-and-compiler-constraints.md)):

   ```sh
   stedgeai generate \
     -m /tmp/rover_demo_bundle/export/rover_demo_v1_trunk_int8.onnx \
     --target stm32n6 \
     --st-neural-art profile-internal-memories-only--default
   ```

2. **Board initialization before first inference:** enable and clock the NPU and
   target AXISRAM pools (`AXISRAM2` / `AXISRAM3-6` disjoint from firmware in
   `FLEXMEM`/`AXISRAM1`), configure RIF/RISAF permissions, load SRAM-resident
   weights per ST's generated initializer contract, and call the pinned
   `LL_ATON` runtime init generated by `stedgeai`.
3. **Implement `mc_nn_trunk_fn` using the exact generated bindings from your
   pinned `stedgeai` delivery** (do not hardcode legacy `ai_network_run` calls):

```c
#include <math.h>
#include "micro_classifier_nn.h"
/* Include the pinned ST Edge AI Core 4.0.1 generated network & LL_ATON headers here. */

static mc_v0_result board_npu_trunk(const void *trunk_ctx,
                                    const float *inputs, size_t input_count,
                                    mc_nn_workspace *ws,
                                    float *features_out, size_t feature_cap) {
    (void)ws; /* NPU uses its own static AXISRAM pool; CPU arena can be NULL/0. */
    const mc_nn_model_desc *model = (const mc_nn_model_desc *)trunk_ctx;
    if (model == NULL || inputs == NULL || features_out == NULL ||
        input_count != (size_t)model->input_count ||
        feature_cap < (size_t)model->feature_count) {
        return MC_V0_ERROR_ARGUMENT;
    }

    /* 1. Quantize inputs[0..input_count-1] into the generated NPU input buffer
     *    using the input scale/zero_point from the generated ST network descriptor
     *    (apply model->input_mean / model->input_inv_std if non-NULL; clean D-Cache
     *    on the NPU input buffer if cached). */

    /* 2. Execute the pinned generated Neural-ART epoch loop (e.g. LL_ATON_RT_Main
     *    wrapped per the generated ST network C file). Return MC_V0_ERROR_DECISION
     *    on any NPU runtime error. */

    /* 3. Invalidate D-Cache on the NPU output buffer (if cached) and dequantize
     *    the INT8 trunk output tensor into features_out[0..model->feature_count-1].
     *    Downstream mc_nn_infer() validates finiteness, runs float32 typed heads,
     *    computes Jev confidence, and encodes the 100-byte CRC32 Decision frame. */

    return MC_NN_OK;
}
```

4. **Switch backends in `mc_hil_config`** with zero edits to
   `micro_classifier_{hil,nn,heads,math,codec}.c`:
   - Set `.trunk_fn = board_npu_trunk`, `.trunk_ctx = &rover_demo_v1_model_desc`.
   - Optionally reclaim the CPU activation arena by setting `.workspace.arena = NULL`
     and `.workspace.arena_bytes = 0u` (`mc_hil_init()` permits a `NULL` arena
     whenever `trunk_fn != NULL`).

---

### 15.5 Step 4 — Probe Over UART/USB with `interface/hil_bridge.py`

1. **Smoke-probe the board** (sends 92-byte v0 `State` frames, validates CRC32,
   `sequence`, and `timestamp_us`, and reports round-trip + on-device
   `latency_us`):

   ```sh
   python -m interface.hil_bridge \
     --port /dev/ttyACM0 \
     --baud 115200 \
     --frames 10 \
     --timeout 0.1
   ```

   Expected per-frame JSON output: `"ok": true`, `"catalogue_version": 1`,
   `"model_version": 1`, non-null `"latency_us"`, and all
   `"qualification_flags": false`.

2. **Fail-closed checks to verify on bring-up:**
   - Disconnect RX or inject corrupt bytes → `HilSession.step_host_action()`
     returns `ok=False` and braking `[0.0, 0.0]`.
   - Force stale/OOD sensor status in `board_build_features()` → board replies
     with a 36-byte `REJECT_STALE_INPUT` / `REJECT_OUT_OF_DOMAIN` frame and host
     commands `[0.0, 0.0]`.
   - Compare NPU outputs against
     `/tmp/rover_demo_bundle/export/rover_demo_v1_golden.json` (`quant_features`
     and `wire_frame_hex`) on the physical board before claiming numerical parity.
