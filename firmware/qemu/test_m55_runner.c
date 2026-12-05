/* Linked Cortex-M55 hard-float test suite executed under QEMU mps3-an547.
 * Exercises firmware/micro_classifier_{codec,history,math,heads,assembly}.c.
 * Emulation verification only; not STM32N657 board or NPU timing evidence.
 */

#include <float.h>
#include <math.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "micro_classifier_assembly.h"
#include "micro_classifier_codec.h"
#include "micro_classifier_heads.h"
#include "micro_classifier_history.h"
#include "micro_classifier_math.h"

void qemu_puts(const char *text);

static int g_failures = 0;

static void check(int condition, const char *name) {
    if (!condition) {
        qemu_puts("[FAIL] ");
        qemu_puts(name);
        qemu_puts("\n");
        ++g_failures;
    }
}

/* Golden vectors matching interface/golden_vectors.json */
static const uint8_t k_state_missing_health[92] = {
    0x4d, 0x43, 0x00, 0x01, 0x44, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00,
    0x2a, 0x00, 0x00, 0x00, 0x50, 0xc3, 0x00, 0x00, 0x07, 0x00, 0x01, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0x00, 0x00, 0x00, 0x3f,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x80, 0x3e, 0x00, 0x00, 0x80, 0x40,
    0x00, 0x00, 0x80, 0x3f, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0xc7, 0xc9, 0xf6, 0x46,
};

static const uint8_t k_decision_ok_synthetic[128] = {
    0x4d, 0x43, 0x00, 0x02, 0x68, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00,
    0x2a, 0x00, 0x00, 0x00, 0x50, 0xc3, 0x00, 0x00, 0xd0, 0x07, 0x00, 0x00,
    0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x0f, 0x00, 0x01, 0x01, 0x00, 0x02,
    0x00, 0x00, 0x80, 0xbf, 0x00, 0x00, 0x40, 0x3f, 0x00, 0x00, 0x80, 0x3e,
    0x02, 0x02, 0x00, 0x04, 0xab, 0xaa, 0xaa, 0x3e, 0x00, 0x00, 0x80, 0x3e,
    0x00, 0x00, 0x00, 0x3f, 0x00, 0x00, 0x00, 0x3e, 0x00, 0x00, 0x00, 0x3e,
    0x03, 0x03, 0x02, 0x04, 0x00, 0x00, 0xc0, 0x3e, 0x00, 0x00, 0x00, 0x3e,
    0x00, 0x00, 0x00, 0x3e, 0x00, 0x00, 0x00, 0x3f, 0x00, 0x00, 0x80, 0x3e,
    0x04, 0x02, 0x01, 0x05, 0x00, 0x00, 0xc0, 0x3e, 0x00, 0x00, 0x00, 0x3e,
    0x00, 0x00, 0x00, 0x3f, 0x00, 0x00, 0x00, 0x3e, 0x00, 0x00, 0x00, 0x3e,
    0x00, 0x00, 0x00, 0x3e, 0x08, 0x81, 0x39, 0x0d,
};

static const uint8_t k_decision_fault[36] = {
    0x4d, 0x43, 0x00, 0x02, 0x0c, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x05, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0xfb, 0x01, 0xa9, 0x17,
};

typedef struct {
    size_t count;
    uint32_t last_sequence;
    uint8_t last_kind;
} stream_capture;

static void on_packet(const mc_v0_packet *packet, void *context) {
    stream_capture *cap = (stream_capture *)context;
    ++cap->count;
    cap->last_kind = packet->kind;
    cap->last_sequence = packet->kind == MC_V0_KIND_STATE
                             ? packet->body.state.sequence
                             : packet->body.decision.sequence;
}

static void test_codec_and_golden(void) {
    const uint8_t check_vec[9] = {'1', '2', '3', '4', '5', '6', '7', '8', '9'};
    check(mc_v0_crc32(check_vec, sizeof(check_vec)) == UINT32_C(0xCBF43926),
          "crc32_check_value");

    mc_v0_state state = {0};
    check(mc_v0_decode_state(k_state_missing_health, sizeof(k_state_missing_health), &state) ==
              MC_V0_DECODE_OK,
          "decode_golden_state");
    check(state.sequence == 42u && state.timestamp_us == 50000u &&
              state.velocity_m_s[0] == 0.5f && state.angular_velocity_rad_s[2] == 0.25f &&
              state.goal_m[0] == 4.0f && state.goal_m[1] == 1.0f,
          "golden_state_fields");

    uint8_t encoded[MC_V0_MAX_FRAME_SIZE];
    size_t written = 0;
    check(mc_v0_encode_state(&state, encoded, sizeof(encoded), &written) == MC_V0_ENCODE_OK &&
              written == sizeof(k_state_missing_health) &&
              memcmp(encoded, k_state_missing_health, written) == 0,
          "encode_golden_state_exact");

    mc_v0_decision decision = {0};
    check(mc_v0_decode_decision(k_decision_ok_synthetic, sizeof(k_decision_ok_synthetic),
                                &decision) == MC_V0_DECODE_OK,
          "decode_golden_decision_cat0");
    check(mc_v0_encode_decision(&decision, encoded, sizeof(encoded), &written) ==
                  MC_V0_ENCODE_OK &&
              written == sizeof(k_decision_ok_synthetic) &&
              memcmp(encoded, k_decision_ok_synthetic, written) == 0,
          "encode_golden_decision_cat0_exact");

    /* Active catalogue 1 (3-question rules, model_version 0, 100 bytes) */
    mc_v0_decision rules = {0};
    rules.sequence = 42u;
    rules.timestamp_us = 50000u;
    rules.latency_us = 2000u;
    rules.status = MC_V0_STATUS_OK;
    rules.model_version = MC_V0_RULES_MODEL_VERSION;
    rules.catalogue_version = MC_V0_RULES_CATALOGUE_VERSION;
    rules.answer_mask = MC_V0_RULES_ANSWER_MASK;
    rules.answers[0] = decision.answers[0];
    rules.answers[1] = decision.answers[1];
    rules.answers[2] = decision.answers[2];
    check(mc_v0_encode_decision(&rules, encoded, sizeof(encoded), &written) ==
                  MC_V0_ENCODE_OK &&
              written == 100u,
          "encode_rules_cat1_100b");
    mc_v0_decision decoded_rules = {0};
    check(mc_v0_decode_decision(encoded, written, &decoded_rules) == MC_V0_DECODE_OK &&
              decoded_rules.catalogue_version == MC_V0_RULES_CATALOGUE_VERSION &&
              decoded_rules.answer_mask == MC_V0_RULES_ANSWER_MASK,
          "decode_rules_cat1_100b");

    /* Stream recovery across noise, corruption and 1-byte feeding */
    mc_v0_stream stream;
    stream_capture cap = {0};
    mc_v0_stream_init(&stream);
    uint8_t broken[sizeof(k_decision_fault)];
    memcpy(broken, k_decision_fault, sizeof(broken));
    broken[sizeof(broken) - 1] ^= 0x01u;
    const uint8_t noise[5] = {0x00, 0xFF, 'M', 'X', 'M'};
    check(mc_v0_stream_feed(&stream, noise, sizeof(noise), on_packet, &cap) == MC_V0_DECODE_OK,
          "stream_noise");
    check(mc_v0_stream_feed(&stream, broken, sizeof(broken), on_packet, &cap) ==
              MC_V0_DECODE_OK,
          "stream_corrupted");
    for (size_t i = 0; i < sizeof(k_state_missing_health); ++i) {
        check(mc_v0_stream_feed(&stream, &k_state_missing_health[i], 1u, on_packet, &cap) ==
                  MC_V0_DECODE_OK,
              "stream_byte_feed");
    }
    check(mc_v0_stream_flush(&stream, on_packet, &cap) == MC_V0_DECODE_OK, "stream_flush");
    check(cap.count == 1u && cap.last_kind == MC_V0_KIND_STATE && cap.last_sequence == 42u &&
              stream.rejected_frames >= 1u && stream.used == 0u,
          "stream_recovered_state");
}

static void test_history(void) {
    mc_v0_state_history hist;
    mc_v0_state_window win;
    mc_v0_state_history_init(&hist);

    mc_v0_state s = {0};
    check(mc_v0_decode_state(k_state_missing_health, sizeof(k_state_missing_health), &s) ==
              MC_V0_DECODE_OK,
          "history_seed_state");
    for (uint32_t tick = 0; tick < 10u; ++tick) {
        s.sequence = tick;
        if (tick == 5u) {
            check(mc_v0_state_history_gap(&hist) == MC_V0_HISTORY_OK, "history_gap");
        } else {
            check(mc_v0_state_history_push(&hist, &s) == MC_V0_HISTORY_OK, "history_push");
        }
    }
    check(mc_v0_state_history_snapshot(&hist, &win) == MC_V0_HISTORY_OK, "history_snapshot");
    /* Ticks 2..9 retained; tick 5 is slot index 3 -> missing */
    check(win.valid_mask == (uint8_t)(0xFFu & ~(1u << 3u)), "history_valid_mask");
    check(win.samples[0].sequence == 2u && win.samples[7].sequence == 9u,
          "history_order_oldest_to_newest");
}

static void test_math_heads_and_assembly(void) {
    /* Extreme logits must stay finite and normalized */
    float probs[5] = {0};
    check(mc_v0_sigmoid(FLT_MAX, probs, 2u) == MC_V0_MATH_OK && probs[0] == 0.0f &&
              probs[1] == 1.0f,
          "sigmoid_flt_max");
    check(mc_v0_sigmoid(-FLT_MAX, probs, 2u) == MC_V0_MATH_OK && probs[0] == 1.0f &&
              probs[1] == 0.0f,
          "sigmoid_neg_flt_max");
    check(mc_v0_sigmoid(NAN, probs, 2u) == MC_V0_ERROR_DECISION, "sigmoid_reject_nan");

    const float logits[4] = {FLT_MAX, -FLT_MAX, 0.0f, FLT_MAX};
    check(mc_v0_softmax(logits, 4u, probs, 4u) == MC_V0_MATH_OK, "softmax_extreme");
    double sum = (double)probs[0] + (double)probs[1] + (double)probs[2] + (double)probs[3];
    check(fabs(sum - 1.0) <= 1e-6 && fabs((double)probs[0] - 0.5) <= 1e-6 &&
              fabs((double)probs[3] - 0.5) <= 1e-6,
          "softmax_extreme_values");

    /* Shewchuk exact partial-sum cancellation check in mc_v0_dense_head */
    const float cancel_features[3] = {1.0e8f, 1.0f, -1.0e8f};
    const float cancel_weights[3] = {1.0f, 1.0f, 1.0f};
    const float cancel_bias[1] = {0.0f};
    float out_logit[1] = {0.0f};
    check(mc_v0_dense_head(cancel_features, 3u, cancel_weights, 3u, cancel_bias, 1u, 1u,
                           out_logit, 1u) == MC_V0_HEAD_OK &&
              out_logit[0] == 1.0f,
          "dense_head_exact_cancellation");

    /* Full 4-head decision assembly on Cortex-M55 */
    static const uint8_t types[4] = {
        MC_V0_TYPE_NOUL, MC_V0_TYPE_CHOICE, MC_V0_TYPE_SCORE, MC_V0_TYPE_CHOICE,
    };
    static const uint8_t counts[4] = {2u, 4u, 4u, 5u};
    mc_v0_decision meta = {0};
    meta.sequence = 7u;
    meta.timestamp_us = 350000u;
    meta.latency_us = 123u;
    meta.status = MC_V0_STATUS_OK;
    meta.model_version = 1u;
    meta.catalogue_version = MC_V0_CATALOGUE_VERSION;
    meta.answer_mask = 15u;
    for (size_t i = 0; i < 4u; ++i) {
        meta.answers[i].question_id = (uint8_t)(i + 1u);
        meta.answers[i].answer_type = types[i];
        meta.answers[i].option_count = counts[i];
        meta.answers[i].selected = 0u;
    }

    const float f[2] = {1.0f, -0.5f};
    const float w0[2] = {0.5f, -1.0f};
    const float b0[1] = {0.25f};
    const float w1[8] = {1.0f, 0.0f, 0.0f, 1.0f, -1.0f, 0.0f, 0.0f, -1.0f};
    const float b1[4] = {0.1f, 0.2f, -0.1f, 0.0f};
    const float w2[8] = {0.2f, 0.3f, -0.2f, 0.1f, 0.5f, -0.5f, 0.0f, 0.4f};
    const float b2[4] = {0.0f, 0.1f, 0.2f, -0.2f};
    const float w3[10] = {0.1f, -0.1f, 0.2f, 0.3f, -0.3f, 0.2f, 0.0f, 0.1f, -0.2f, 0.4f};
    const float b3[5] = {0.0f, 0.1f, 0.0f, -0.1f, 0.2f};
    const mc_v0_head_input inputs[4] = {
        {f, 2u, w0, 2u, b0, 1u},
        {f, 2u, w1, 8u, b1, 4u},
        {f, 2u, w2, 8u, b2, 4u},
        {f, 2u, w3, 10u, b3, 5u},
    };
    mc_v0_decision assembled = {0};
    check(mc_v0_assemble_decision(&meta, inputs, 4u, &assembled) == MC_V0_ASSEMBLY_OK,
          "assemble_decision_ok");
    check(assembled.answers[0].confidence == -1.0f &&
              isfinite(assembled.answers[1].confidence) &&
              isfinite(assembled.answers[2].confidence) &&
              isfinite(assembled.answers[3].confidence),
          "assemble_decision_confidences");

    uint8_t wire[MC_V0_MAX_FRAME_SIZE];
    size_t written = 0;
    check(mc_v0_encode_decision(&assembled, wire, sizeof(wire), &written) == MC_V0_ENCODE_OK &&
              written == MC_V0_MAX_FRAME_SIZE,
          "assemble_decision_reencode_128b");
}

int main(void) {
    qemu_puts("[QEMU-M55] Starting Cortex-M55 hard-float reference suite...\n");
    test_codec_and_golden();
    test_history();
    test_math_heads_and_assembly();
    if (g_failures == 0) {
        qemu_puts("[QEMU-M55] ALL CHECKS PASSED\n");
        return 0;
    }
    qemu_puts("[QEMU-M55] SUITE FAILED\n");
    return 1;
}
