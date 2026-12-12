#include "micro_classifier_hil.h"

#include <float.h>
#include <string.h>

#if defined(__FAST_MATH__) || (defined(__FINITE_MATH_ONLY__) && __FINITE_MATH_ONLY__ > 0)
#error "HIL packet runner requires finite-value checks; fast math is unsupported"
#endif

_Static_assert(sizeof(float) == 4 && FLT_RADIX == 2 && FLT_MANT_DIG == 24 &&
               FLT_MAX_EXP == 128 && FLT_MIN_EXP == -125,
               "HIL packet runner requires IEEE-754 binary32 float");
_Static_assert(DBL_MANT_DIG >= 53 && DBL_MAX_EXP >= 1024 && DBL_MIN_EXP <= -1021,
               "HIL packet runner requires at least binary64 precision and range");

static int model_matches_v0_wire_catalogue(const mc_nn_model_desc *model) {
    static const uint8_t k_types[4] = {
        MC_V0_TYPE_NOUL,
        MC_V0_TYPE_CHOICE,
        MC_V0_TYPE_SCORE,
        MC_V0_TYPE_CHOICE,
    };
    static const uint8_t k_counts[4] = {
        MC_V0_PATH_BLOCKED_OPTION_COUNT,
        MC_V0_CLEAR_SECTOR_OPTION_COUNT,
        MC_V0_SPEED_TIER_OPTION_COUNT,
        MC_V0_MODE_OPTION_COUNT,
    };
    uint16_t expected_heads = 0u;
    if (model->catalogue_version == MC_V0_RULES_CATALOGUE_VERSION) {
        expected_heads = 3u;
    } else if (model->catalogue_version == MC_V0_CATALOGUE_VERSION) {
        expected_heads = 4u;
    } else {
        return 0;
    }
    if (model->head_count != expected_heads) {
        return 0;
    }
    for (uint16_t i = 0u; i < expected_heads; ++i) {
        const mc_nn_head_desc *head = &model->heads[i];
        if (head->question_id != (uint8_t)(i + 1u) ||
            head->answer_type != k_types[i] ||
            head->option_count != k_counts[i]) {
            return 0;
        }
    }
    return 1;
}

mc_v0_result mc_hil_init(mc_hil_runner *runner, const mc_hil_config *config) {
    if (runner == NULL || config == NULL || config->model == NULL ||
        config->feature_fn == NULL || config->tx_fn == NULL ||
        config->input_buf == NULL || config->workspace.features == NULL) {
        return MC_V0_ERROR_ARGUMENT;
    }
    mc_v0_result valid = mc_nn_validate_model(config->model);
    if (valid != MC_NN_OK) {
        return valid;
    }
    if (!model_matches_v0_wire_catalogue(config->model)) {
        return MC_V0_ERROR_ARGUMENT;
    }
    if (config->input_cap < (size_t)config->model->input_count ||
        config->workspace.feature_cap < (size_t)config->model->feature_count) {
        return MC_V0_ERROR_LENGTH;
    }
    if (config->trunk_fn == NULL) {
        if (config->workspace.arena == NULL) {
            return MC_V0_ERROR_ARGUMENT;
        }
        if (config->workspace.arena_bytes < config->model->required_arena_bytes) {
            return MC_V0_ERROR_LENGTH;
        }
    }

    memset(runner, 0, sizeof(*runner));
    runner->config = *config;
    mc_v0_stream_init(&runner->stream);
    runner->last_tx_result = MC_HIL_OK;
    runner->initialized = 1u;
    return MC_HIL_OK;
}

static uint32_t read_clock_us(const mc_hil_config *cfg) {
    if (cfg->clock_fn != NULL) {
        return cfg->clock_fn(cfg->clock_ctx);
    }
    return 0u;
}

mc_v0_result mc_hil_step_state(mc_hil_runner *runner, const mc_v0_state *state) {
    if (runner == NULL || state == NULL || runner->initialized != 1u) {
        return MC_V0_ERROR_ARGUMENT;
    }
    mc_v0_result state_ok = mc_v0_validate_state(state);
    if (state_ok != MC_V0_DECODE_OK) {
        return state_ok;
    }

    const mc_nn_model_desc *model = runner->config.model;
    uint32_t start_us = read_clock_us(&runner->config);

    mc_v0_decision dec;
    memset(&dec, 0, sizeof(dec));
    dec.sequence = state->sequence;
    dec.timestamp_us = state->timestamp_us;
    dec.model_version = model->model_version;
    dec.catalogue_version = model->catalogue_version;

    uint16_t feat_status = runner->config.feature_fn(
        runner->config.feature_ctx, state, runner->config.input_buf,
        (size_t)model->input_count);

    if (feat_status != MC_V0_STATUS_OK) {
        dec.status = (feat_status <= MC_V0_STATUS_FAULT)
                         ? feat_status
                         : (uint16_t)MC_V0_STATUS_FAULT;
        dec.answer_mask = 0u;
        ++runner->frames_rejected;
    } else {
        mc_v0_result infer_res = mc_nn_infer(
            model, runner->config.trunk_fn, runner->config.trunk_ctx,
            runner->config.input_buf, (size_t)model->input_count,
            &runner->config.workspace, dec.answers, (size_t)model->head_count);
        if (infer_res != MC_NN_OK) {
            memset(dec.answers, 0, sizeof(dec.answers));
            dec.status = MC_V0_STATUS_FAULT;
            dec.answer_mask = 0u;
            ++runner->frames_rejected;
        } else {
            dec.status = MC_V0_STATUS_OK;
            dec.answer_mask =
                (model->catalogue_version == MC_V0_RULES_CATALOGUE_VERSION)
                    ? (uint16_t)MC_V0_RULES_ANSWER_MASK
                    : UINT16_C(15);
            ++runner->frames_ok;
        }
    }

    uint32_t end_us = read_clock_us(&runner->config);
    dec.latency_us = end_us - start_us;
    ++runner->frames_processed;

    uint8_t frame[MC_V0_MAX_FRAME_SIZE];
    size_t written = 0u;
    mc_v0_result enc_res =
        mc_v0_encode_decision(&dec, frame, sizeof(frame), &written);
    if (enc_res != MC_V0_ENCODE_OK) {
        /* Fail closed: fall back to a clean 36-byte FAULT frame. */
        if (dec.status == MC_V0_STATUS_OK && runner->frames_ok > 0u) {
            --runner->frames_ok;
            ++runner->frames_rejected;
        }
        memset(dec.answers, 0, sizeof(dec.answers));
        dec.status = MC_V0_STATUS_FAULT;
        dec.answer_mask = 0u;
        enc_res = mc_v0_encode_decision(&dec, frame, sizeof(frame), &written);
        if (enc_res != MC_V0_ENCODE_OK) {
            return enc_res;
        }
    }

    mc_v0_result tx_res = runner->config.tx_fn(runner->config.tx_ctx, frame, written);
    runner->last_tx_result = tx_res;
    if (tx_res != MC_HIL_OK) {
        ++runner->tx_errors;
    }
    return tx_res;
}

static void on_hil_packet(const mc_v0_packet *packet, void *context) {
    if (packet == NULL || context == NULL) {
        return;
    }
    if (packet->kind != MC_V0_KIND_STATE) {
        return;
    }
    mc_hil_runner *runner = (mc_hil_runner *)context;
    (void)mc_hil_step_state(runner, &packet->body.state);
}

mc_v0_result mc_hil_feed(mc_hil_runner *runner, const uint8_t *rx_bytes,
                         size_t rx_len) {
    if (runner == NULL || runner->initialized != 1u) {
        return MC_V0_ERROR_ARGUMENT;
    }
    if (rx_len > 0u && rx_bytes == NULL) {
        return MC_V0_ERROR_ARGUMENT;
    }
    runner->last_tx_result = MC_HIL_OK;
    mc_v0_result res = mc_v0_stream_feed(&runner->stream, rx_bytes, rx_len,
                                         on_hil_packet, runner);
    if (res != MC_V0_DECODE_OK) {
        return res;
    }
    return runner->last_tx_result;
}

mc_v0_result mc_hil_flush(mc_hil_runner *runner) {
    if (runner == NULL || runner->initialized != 1u) {
        return MC_V0_ERROR_ARGUMENT;
    }
    runner->last_tx_result = MC_HIL_OK;
    mc_v0_result res = mc_v0_stream_flush(&runner->stream, on_hil_packet, runner);
    if (res != MC_V0_DECODE_OK) {
        return res;
    }
    return runner->last_tx_result;
}
