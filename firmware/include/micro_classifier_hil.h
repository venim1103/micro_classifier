#ifndef MICRO_CLASSIFIER_HIL_H
#define MICRO_CLASSIFIER_HIL_H

#include <stddef.h>
#include <stdint.h>

#include "micro_classifier_codec.h"
#include "micro_classifier_nn.h"

#define MC_HIL_OK MC_V0_DECODE_OK

/* Build model inputs[input_count] from decoded host state + on-module sensors.
 * Return MC_V0_STATUS_OK (0) to execute inference, or a non-OK status code
 * (e.g. MC_V0_STATUS_REJECT_STALE_INPUT / MC_V0_STATUS_REJECT_OUT_OF_DOMAIN /
 * MC_V0_STATUS_FAULT) to fail closed with a 36-byte rejection frame.
 */
typedef uint16_t (*mc_hil_feature_fn)(const void *feature_ctx,
                                      const mc_v0_state *state,
                                      float *inputs_out, size_t input_count);

/* Optional monotonic microsecond clock for latency_us measurement. */
typedef uint32_t (*mc_hil_clock_us_fn)(const void *clock_ctx);

/* Transport-agnostic frame TX callback (UART/USB/SPI/loopback). */
typedef mc_v0_result (*mc_hil_tx_fn)(void *tx_ctx, const uint8_t *frame,
                                     size_t frame_len);

typedef struct {
    const mc_nn_model_desc *model;
    mc_nn_trunk_fn trunk_fn;        /* NULL -> mc_nn_trunk_cpu */
    const void *trunk_ctx;          /* NULL -> model */
    mc_hil_feature_fn feature_fn;   /* required */
    const void *feature_ctx;
    mc_hil_clock_us_fn clock_fn;    /* optional: NULL -> latency_us = 0 */
    const void *clock_ctx;
    mc_hil_tx_fn tx_fn;             /* required */
    void *tx_ctx;
    mc_nn_workspace workspace;      /* caller-owned arena + feature buffer */
    float *input_buf;               /* caller-owned [model->input_count] */
    size_t input_cap;
} mc_hil_config;

typedef struct {
    mc_hil_config config;
    mc_v0_stream stream;
    uint32_t frames_processed;
    uint32_t frames_ok;
    uint32_t frames_rejected;
    uint32_t tx_errors;
    mc_v0_result last_tx_result;
    uint8_t initialized;
} mc_hil_runner;

mc_v0_result mc_hil_init(mc_hil_runner *runner, const mc_hil_config *config);

mc_v0_result mc_hil_step_state(mc_hil_runner *runner, const mc_v0_state *state);

mc_v0_result mc_hil_feed(mc_hil_runner *runner, const uint8_t *rx_bytes,
                         size_t rx_len);

mc_v0_result mc_hil_flush(mc_hil_runner *runner);

#endif
