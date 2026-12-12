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
#include "micro_classifier_hil.h"
#include "micro_classifier_history.h"
#include "micro_classifier_math.h"
#include "micro_classifier_nn.h"
#include "micro_classifier_rules.h"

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

/* All five golden vectors matching interface/golden_vectors.json */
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

static const uint8_t k_state_unknown[92] = {
    0x4d, 0x43, 0x00, 0x01, 0x44, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x01, 0x00,
    0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff,
    0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x44, 0xe8, 0x5a, 0x54,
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

static const uint8_t k_decision_stale[36] = {
    0x4d, 0x43, 0x00, 0x02, 0x0c, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00,
    0x2a, 0x00, 0x00, 0x00, 0x50, 0xc3, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x02, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x0c, 0xd1, 0xdd, 0x0d,
};

static const uint8_t k_decision_fault[36] = {
    0x4d, 0x43, 0x00, 0x02, 0x0c, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x05, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0xfb, 0x01, 0xa9, 0x17,
};

typedef struct {
    size_t count;
    uint32_t sequences[16];
    uint8_t kinds[16];
} stream_capture;

static void on_packet(const mc_v0_packet *packet, void *context) {
    stream_capture *cap = (stream_capture *)context;
    if (cap->count < 16u) {
        cap->kinds[cap->count] = packet->kind;
        cap->sequences[cap->count] = packet->kind == MC_V0_KIND_STATE
                                         ? packet->body.state.sequence
                                         : packet->body.decision.sequence;
    }
    ++cap->count;
}

static void test_codec_and_golden(void) {
    const uint8_t check_vec[9] = {'1', '2', '3', '4', '5', '6', '7', '8', '9'};
    check(mc_v0_crc32(check_vec, sizeof(check_vec)) == UINT32_C(0xCBF43926),
          "crc32_check_value");

    uint8_t encoded[MC_V0_MAX_FRAME_SIZE];
    size_t written = 0;

    /* Golden 1: state_missing_health */
    mc_v0_state state = {0};
    check(mc_v0_decode_state(k_state_missing_health, sizeof(k_state_missing_health), &state) ==
              MC_V0_DECODE_OK,
          "decode_golden_state_missing_health");
    check(state.sequence == 42u && state.timestamp_us == 50000u &&
              state.velocity_m_s[0] == 0.5f && state.angular_velocity_rad_s[2] == 0.25f &&
              state.goal_m[0] == 4.0f && state.goal_m[1] == 1.0f,
          "golden_state_fields");
    check(mc_v0_encode_state(&state, encoded, sizeof(encoded), &written) == MC_V0_ENCODE_OK &&
              written == sizeof(k_state_missing_health) &&
              memcmp(encoded, k_state_missing_health, written) == 0,
          "encode_golden_state_missing_health_exact");

    /* Golden 2: state_unknown */
    mc_v0_state unknown_state = {0};
    check(mc_v0_decode_state(k_state_unknown, sizeof(k_state_unknown), &unknown_state) ==
              MC_V0_DECODE_OK,
          "decode_golden_state_unknown");
    check(unknown_state.validity == 0u &&
              unknown_state.ages_us[0] == MC_V0_UNKNOWN_AGE_US &&
              unknown_state.ages_us[4] == MC_V0_UNKNOWN_AGE_US,
          "golden_state_unknown_fields");
    check(mc_v0_encode_state(&unknown_state, encoded, sizeof(encoded), &written) ==
                  MC_V0_ENCODE_OK &&
              written == sizeof(k_state_unknown) &&
              memcmp(encoded, k_state_unknown, written) == 0,
          "encode_golden_state_unknown_exact");

    /* Golden 3: decision_ok_synthetic */
    mc_v0_decision decision = {0};
    check(mc_v0_decode_decision(k_decision_ok_synthetic, sizeof(k_decision_ok_synthetic),
                                &decision) == MC_V0_DECODE_OK,
          "decode_golden_decision_cat0");
    check(mc_v0_encode_decision(&decision, encoded, sizeof(encoded), &written) ==
                  MC_V0_ENCODE_OK &&
              written == sizeof(k_decision_ok_synthetic) &&
              memcmp(encoded, k_decision_ok_synthetic, written) == 0,
          "encode_golden_decision_cat0_exact");

    /* Golden 4 & 5: decision_stale and decision_fault */
    mc_v0_decision stale = {0};
    check(mc_v0_decode_decision(k_decision_stale, sizeof(k_decision_stale), &stale) ==
                  MC_V0_DECODE_OK &&
              stale.status == MC_V0_STATUS_REJECT_STALE_INPUT && stale.sequence == 42u &&
              stale.answer_mask == 0u,
          "decode_golden_decision_stale");
    check(mc_v0_encode_decision(&stale, encoded, sizeof(encoded), &written) == MC_V0_ENCODE_OK &&
              written == sizeof(k_decision_stale) &&
              memcmp(encoded, k_decision_stale, written) == 0,
          "encode_golden_decision_stale_exact");

    mc_v0_decision fault = {0};
    check(mc_v0_decode_decision(k_decision_fault, sizeof(k_decision_fault), &fault) ==
                  MC_V0_DECODE_OK &&
              fault.status == MC_V0_STATUS_FAULT && fault.answer_mask == 0u,
          "decode_golden_decision_fault");
    check(mc_v0_encode_decision(&fault, encoded, sizeof(encoded), &written) == MC_V0_ENCODE_OK &&
              written == sizeof(k_decision_fault) &&
              memcmp(encoded, k_decision_fault, written) == 0,
          "encode_golden_decision_fault_exact");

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
    check(mc_v0_encode_decision(&rules, encoded, sizeof(encoded), &written) == MC_V0_ENCODE_OK &&
              written == 100u,
          "encode_rules_cat1_100b");
    mc_v0_decision decoded_rules = {0};
    check(mc_v0_decode_decision(encoded, written, &decoded_rules) == MC_V0_DECODE_OK &&
              decoded_rules.catalogue_version == MC_V0_RULES_CATALOGUE_VERSION &&
              decoded_rules.model_version == MC_V0_RULES_MODEL_VERSION &&
              decoded_rules.answer_mask == MC_V0_RULES_ANSWER_MASK,
          "decode_rules_cat1_100b");

    /* Active catalogue 1 trained student (3-question, model_version >= 1, 100 bytes) */
    mc_v0_decision student_cat1 = rules;
    student_cat1.model_version = 1u;
    check(mc_v0_encode_decision(&student_cat1, encoded, sizeof(encoded), &written) ==
                  MC_V0_ENCODE_OK &&
              written == 100u,
          "encode_student_cat1_100b");
    mc_v0_decision decoded_student = {0};
    check(mc_v0_decode_decision(encoded, written, &decoded_student) == MC_V0_DECODE_OK &&
              decoded_student.catalogue_version == MC_V0_RULES_CATALOGUE_VERSION &&
              decoded_student.model_version == 1u &&
              decoded_student.answer_mask == MC_V0_RULES_ANSWER_MASK,
          "decode_student_cat1_100b");
}

static void test_codec_negative_and_boundaries(void) {
    mc_v0_state state = {0};
    mc_v0_decision decision = {0};
    uint8_t buf[MC_V0_MAX_FRAME_SIZE];
    size_t written = 0;

    /* NULL arguments and short capacities */
    check(mc_v0_validate_state(NULL) == MC_V0_ERROR_ARGUMENT, "validate_state_null");
    check(mc_v0_decode_state(NULL, 92u, &state) == MC_V0_ERROR_ARGUMENT, "decode_state_null");
    check(mc_v0_decode_decision(NULL, 36u, &decision) == MC_V0_ERROR_ARGUMENT,
          "decode_decision_null");
    check(mc_v0_decode_state(k_state_missing_health, sizeof(k_state_missing_health), &state) ==
              MC_V0_DECODE_OK,
          "seed_valid_state_for_neg");
    check(mc_v0_encode_state(&state, buf, MC_V0_STATE_FRAME_SIZE - 1u, &written) ==
              MC_V0_ERROR_LENGTH,
          "encode_state_short_capacity");

    /* Truncation, CRC corruption, bad magic (with valid CRC), wrong kind */
    check(mc_v0_decode_state(k_state_missing_health, sizeof(k_state_missing_health) - 1u,
                             &state) == MC_V0_ERROR_LENGTH,
          "decode_state_truncated");
    uint8_t bad_crc[sizeof(k_state_missing_health)];
    memcpy(bad_crc, k_state_missing_health, sizeof(bad_crc));
    bad_crc[sizeof(bad_crc) - 1u] ^= 0x80u;
    check(mc_v0_decode_state(bad_crc, sizeof(bad_crc), &state) == MC_V0_ERROR_CRC,
          "decode_state_bad_crc");

    uint8_t bad_magic[sizeof(k_decision_fault)];
    memcpy(bad_magic, k_decision_fault, sizeof(bad_magic));
    bad_magic[0] = 'X';
    uint32_t bad_magic_crc = mc_v0_crc32(bad_magic, sizeof(bad_magic) - MC_V0_CRC_SIZE);
    bad_magic[sizeof(bad_magic) - 4u] = (uint8_t)(bad_magic_crc & 0xFFu);
    bad_magic[sizeof(bad_magic) - 3u] = (uint8_t)((bad_magic_crc >> 8) & 0xFFu);
    bad_magic[sizeof(bad_magic) - 2u] = (uint8_t)((bad_magic_crc >> 16) & 0xFFu);
    bad_magic[sizeof(bad_magic) - 1u] = (uint8_t)((bad_magic_crc >> 24) & 0xFFu);
    check(mc_v0_decode_decision(bad_magic, sizeof(bad_magic), &decision) == MC_V0_ERROR_HEADER,
          "decode_decision_bad_magic");
    check(mc_v0_decode_decision(k_state_missing_health, sizeof(k_state_missing_health),
                                &decision) == MC_V0_ERROR_HEADER,
          "decode_state_as_decision_rejected");

    /* State domain rejections: NaN, battery > 1.0, unknown bit in validity, invalid age */
    mc_v0_state bad_state = state;
    bad_state.velocity_m_s[0] = NAN;
    check(mc_v0_encode_state(&bad_state, buf, sizeof(buf), &written) == MC_V0_ERROR_STATE,
          "encode_state_nan_velocity");

    bad_state = state;
    bad_state.validity |= MC_V0_VALID_BATTERY;
    bad_state.ages_us[3] = 0u;
    bad_state.battery_fraction = 1.01f;
    check(mc_v0_validate_state(&bad_state) == MC_V0_ERROR_STATE, "validate_state_battery_gt1");

    bad_state = state;
    bad_state.validity |= 0x0020u;
    check(mc_v0_validate_state(&bad_state) == MC_V0_ERROR_STATE, "validate_state_reserved_bit");

    bad_state = state;
    bad_state.ages_us[0] = MC_V0_UNKNOWN_AGE_US;
    check(mc_v0_validate_state(&bad_state) == MC_V0_ERROR_STATE, "validate_state_valid_unknown_age");

    /* Decision domain rejections: NaN prob, unnormalized probs, bad rules mask */
    check(mc_v0_decode_decision(k_decision_ok_synthetic, sizeof(k_decision_ok_synthetic),
                                &decision) == MC_V0_DECODE_OK,
          "seed_valid_decision_for_neg");
    mc_v0_decision bad_dec = decision;
    bad_dec.answers[1].probabilities[0] = NAN;
    check(mc_v0_encode_decision(&bad_dec, buf, sizeof(buf), &written) == MC_V0_ERROR_DECISION,
          "encode_decision_nan_prob");

    bad_dec = decision;
    bad_dec.answers[0].probabilities[0] = 0.9f;
    bad_dec.answers[0].probabilities[1] = 0.9f;
    check(mc_v0_encode_decision(&bad_dec, buf, sizeof(buf), &written) == MC_V0_ERROR_DECISION,
          "encode_decision_unnormalized_prob");

    bad_dec = decision;
    bad_dec.catalogue_version = MC_V0_RULES_CATALOGUE_VERSION;
    bad_dec.model_version = MC_V0_RULES_MODEL_VERSION;
    bad_dec.answer_mask = 15u; /* catalogue 1 forbids question 4 */
    check(mc_v0_encode_decision(&bad_dec, buf, sizeof(buf), &written) == MC_V0_ERROR_DECISION,
          "encode_decision_cat1_forbids_q4");

    /* Confidence helper null / bad option check */
    double conf = 0.0;
    check(mc_v0_answer_confidence(NULL, &conf) == MC_V0_ERROR_ARGUMENT, "confidence_null");
    mc_v0_answer bad_ans = decision.answers[1];
    bad_ans.selected = bad_ans.option_count;
    check(mc_v0_answer_confidence(&bad_ans, &conf) == MC_V0_ERROR_DECISION,
          "confidence_selected_oob");
}

static void feed_in_chunks(mc_v0_stream *stream, const uint8_t *data, size_t len, size_t step,
                           stream_capture *cap) {
    size_t offset = 0u;
    while (offset < len) {
        size_t chunk = (len - offset) < step ? (len - offset) : step;
        check(mc_v0_stream_feed(stream, data + offset, chunk, on_packet, cap) == MC_V0_DECODE_OK,
              "stream_chunk_feed");
        offset += chunk;
    }
}

static void test_stream_stress(void) {
    mc_v0_stream stream;
    stream_capture cap;
    memset(&cap, 0, sizeof(cap));
    mc_v0_stream_init(&stream);

    /* False sync headers + corrupted frame + all 5 golden frames in prime chunk sizes */
    const uint8_t false_sync[24] = {
        0x00, 0xFF, 'M', 'C', 0x00, 0x01, 0xFF, 0x00, 0x00, 0x00, 'M', 'X',
        'M',  'C',  0x99, 0x02, 0x0c, 0x00, 0x00, 0x00, 0xAA, 0xBB, 'M', 'C',
    };
    uint8_t broken[sizeof(k_decision_fault)];
    memcpy(broken, k_decision_fault, sizeof(broken));
    broken[sizeof(broken) - 1u] ^= 0x01u;

    feed_in_chunks(&stream, false_sync, sizeof(false_sync), 3u, &cap);
    feed_in_chunks(&stream, broken, sizeof(broken), 5u, &cap);
    feed_in_chunks(&stream, k_state_missing_health, sizeof(k_state_missing_health), 1u, &cap);
    feed_in_chunks(&stream, false_sync, 7u, 7u, &cap);
    feed_in_chunks(&stream, k_state_unknown, sizeof(k_state_unknown), 13u, &cap);
    feed_in_chunks(&stream, k_decision_ok_synthetic, sizeof(k_decision_ok_synthetic), 7u, &cap);
    feed_in_chunks(&stream, broken, sizeof(broken), 11u, &cap);
    feed_in_chunks(&stream, k_decision_stale, sizeof(k_decision_stale), 3u, &cap);
    feed_in_chunks(&stream, k_decision_fault, sizeof(k_decision_fault), 1u, &cap);
    check(mc_v0_stream_flush(&stream, on_packet, &cap) == MC_V0_DECODE_OK, "stream_flush");

    check(cap.count == 5u && stream.used == 0u && stream.rejected_frames >= 3u,
          "stream_stress_count_and_rejected");
    check(cap.kinds[0] == MC_V0_KIND_STATE && cap.sequences[0] == 42u &&
              cap.kinds[1] == MC_V0_KIND_STATE && cap.sequences[1] == 0u &&
              cap.kinds[2] == MC_V0_KIND_DECISION && cap.sequences[2] == 42u &&
              cap.kinds[3] == MC_V0_KIND_DECISION && cap.sequences[3] == 42u &&
              cap.kinds[4] == MC_V0_KIND_DECISION && cap.sequences[4] == 0u,
          "stream_stress_exact_order");
}

static void test_history(void) {
    mc_v0_state_history hist;
    mc_v0_state_window win;
    mc_v0_state_history_init(&hist);

    mc_v0_state s = {0};
    check(mc_v0_decode_state(k_state_missing_health, sizeof(k_state_missing_health), &s) ==
              MC_V0_DECODE_OK,
          "history_seed_state");
    for (uint32_t tick = 0; tick < 20u; ++tick) {
        s.sequence = tick;
        if (tick == 15u) {
            check(mc_v0_state_history_gap(&hist) == MC_V0_HISTORY_OK, "history_gap");
        } else {
            check(mc_v0_state_history_push(&hist, &s) == MC_V0_HISTORY_OK, "history_push");
        }
    }
    /* Invalid push must be rejected without mutating ring state */
    mc_v0_state bad = s;
    bad.velocity_m_s[0] = INFINITY;
    check(mc_v0_state_history_push(&hist, &bad) == MC_V0_ERROR_STATE, "history_reject_inf");

    check(mc_v0_state_history_snapshot(&hist, &win) == MC_V0_HISTORY_OK, "history_snapshot");
    /* Ticks 12..19 retained; tick 15 is slot index 3 -> missing */
    check(win.valid_mask == (uint8_t)(0xFFu & ~(1u << 3u)), "history_valid_mask");
    check(win.samples[0].sequence == 12u && win.samples[7].sequence == 19u,
          "history_order_oldest_to_newest");

    /* Corrupted next index guard */
    hist.next = (uint8_t)MC_V0_STATE_HISTORY_TICKS;
    check(mc_v0_state_history_snapshot(&hist, &win) == MC_V0_ERROR_ARGUMENT,
          "history_reject_bad_next");
    check(mc_v0_state_history_gap(&hist) == MC_V0_ERROR_ARGUMENT, "history_gap_bad_next");
}

static void test_math_heads_and_assembly(void) {
    /* Extreme, subnormal, and non-finite logits */
    float probs[5] = {0};
    check(mc_v0_sigmoid(FLT_MAX, probs, 2u) == MC_V0_MATH_OK && probs[0] == 0.0f &&
              probs[1] == 1.0f,
          "sigmoid_flt_max");
    check(mc_v0_sigmoid(-FLT_MAX, probs, 2u) == MC_V0_MATH_OK && probs[0] == 1.0f &&
              probs[1] == 0.0f,
          "sigmoid_neg_flt_max");
    check(mc_v0_sigmoid(FLT_TRUE_MIN, probs, 2u) == MC_V0_MATH_OK &&
              fabs((double)probs[0] - 0.5) <= 1e-6 && fabs((double)probs[1] - 0.5) <= 1e-6,
          "sigmoid_subnormal");
    check(mc_v0_sigmoid(NAN, probs, 2u) == MC_V0_ERROR_DECISION, "sigmoid_reject_nan");
    check(mc_v0_sigmoid(INFINITY, probs, 2u) == MC_V0_ERROR_DECISION, "sigmoid_reject_inf");
    check(mc_v0_sigmoid(0.0f, probs, 1u) == MC_V0_ERROR_LENGTH, "sigmoid_short_cap");

    const float logits[4] = {FLT_MAX, -FLT_MAX, 0.0f, FLT_MAX};
    check(mc_v0_softmax(logits, 4u, probs, 4u) == MC_V0_MATH_OK, "softmax_extreme");
    double sum = (double)probs[0] + (double)probs[1] + (double)probs[2] + (double)probs[3];
    check(fabs(sum - 1.0) <= 1e-6 && fabs((double)probs[0] - 0.5) <= 1e-6 &&
              fabs((double)probs[3] - 0.5) <= 1e-6,
          "softmax_extreme_values");
    check(mc_v0_softmax(logits, 3u, probs, 4u) == MC_V0_ERROR_ARGUMENT, "softmax_invalid_count");
    check(mc_v0_softmax(logits, 4u, probs, 3u) == MC_V0_ERROR_LENGTH, "softmax_short_cap");
    const float bad_logits[2] = {0.0f, -INFINITY};
    check(mc_v0_softmax(bad_logits, 2u, probs, 2u) == MC_V0_ERROR_DECISION,
          "softmax_reject_neg_inf");

    /* Shewchuk exact partial-sum cancellation check in mc_v0_dense_head */
    const float cancel_features[3] = {1.0e8f, 1.0f, -1.0e8f};
    const float cancel_weights[3] = {1.0f, 1.0f, 1.0f};
    const float cancel_bias[1] = {0.0f};
    float out_logit[5] = {0.0f};
    check(mc_v0_dense_head(cancel_features, 3u, cancel_weights, 3u, cancel_bias, 1u, 1u,
                           out_logit, 1u) == MC_V0_HEAD_OK &&
              out_logit[0] == 1.0f,
          "dense_head_exact_cancellation");

    /* Full max-dimension dense head (256 features x 5 outputs) exercising max M55 stack */
    static float max_features[MC_V0_HEAD_MAX_FEATURES];
    static float max_weights[MC_V0_HEAD_MAX_FEATURES * MC_V0_HEAD_MAX_OUTPUTS];
    const float max_biases[MC_V0_HEAD_MAX_OUTPUTS] = {0.5f, -0.5f, 1.0f, -1.0f, 0.25f};
    for (size_t c = 0; c < MC_V0_HEAD_MAX_FEATURES; ++c) {
        max_features[c] = (c % 2u == 0u) ? 1.0f : -1.0f;
    }
    for (size_t r = 0; r < MC_V0_HEAD_MAX_OUTPUTS; ++r) {
        for (size_t c = 0; c < MC_V0_HEAD_MAX_FEATURES; ++c) {
            max_weights[r * MC_V0_HEAD_MAX_FEATURES + c] =
                (c == 0u) ? (float)(r + 1u) : 0.5f;
        }
    }
    check(mc_v0_dense_head(max_features, MC_V0_HEAD_MAX_FEATURES, max_weights,
                           MC_V0_HEAD_MAX_FEATURES * MC_V0_HEAD_MAX_OUTPUTS, max_biases,
                           MC_V0_HEAD_MAX_OUTPUTS, MC_V0_HEAD_MAX_OUTPUTS, out_logit,
                           MC_V0_HEAD_MAX_OUTPUTS) == MC_V0_HEAD_OK,
          "dense_head_max_256x5_ok");
    /* Column 0 contributes (r+1), columns 1..255 have 127 (+1)*0.5 and 128 (-1)*0.5 -> -0.5 */
    for (size_t r = 0; r < MC_V0_HEAD_MAX_OUTPUTS; ++r) {
        float expected = (float)(r + 1u) - 0.5f + max_biases[r];
        check(fabs((double)out_logit[r] - (double)expected) <= 1e-5,
              "dense_head_max_256x5_values");
    }

    /* Dense head overflow & bounds checks */
    const float huge_f[1] = {FLT_MAX};
    const float huge_w[1] = {2.0f};
    check(mc_v0_dense_head(huge_f, 1u, huge_w, 1u, cancel_bias, 1u, 1u, out_logit, 1u) ==
              MC_V0_ERROR_DECISION,
          "dense_head_reject_overflow");
    check(mc_v0_dense_head(max_features, MC_V0_HEAD_MAX_FEATURES + 1u, max_weights,
                           MC_V0_HEAD_MAX_FEATURES * MC_V0_HEAD_MAX_OUTPUTS, max_biases, 5u, 1u,
                           out_logit, 1u) == MC_V0_ERROR_ARGUMENT,
          "dense_head_reject_too_many_features");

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

    /* Assembly negative checks must fail without mutating output */
    mc_v0_decision sentinel = assembled;
    check(mc_v0_assemble_decision(&meta, inputs, 3u, &sentinel) == MC_V0_ERROR_ARGUMENT &&
              memcmp(&sentinel, &assembled, sizeof(sentinel)) == 0,
          "assemble_reject_wrong_count");
    mc_v0_decision bad_meta = meta;
    bad_meta.answer_mask = 7u;
    check(mc_v0_assemble_decision(&bad_meta, inputs, 4u, &sentinel) == MC_V0_ERROR_DECISION &&
              memcmp(&sentinel, &assembled, sizeof(sentinel)) == 0,
          "assemble_reject_wrong_mask");
    const float nan_f[2] = {NAN, 0.0f};
    mc_v0_head_input bad_inputs[4] = {inputs[0], inputs[1], inputs[2], inputs[3]};
    bad_inputs[2].features = nan_f;
    check(mc_v0_assemble_decision(&meta, bad_inputs, 4u, &sentinel) == MC_V0_ERROR_DECISION &&
              memcmp(&sentinel, &assembled, sizeof(sentinel)) == 0,
          "assemble_reject_nan_feature");
}

static void fill_floor_frame(mc_v0_rules_input *in, const mc_v0_rules_config *cfg) {
    memset(in, 0, sizeof(*in));
    in->tick = 0u;
    in->time_s = 0.0;
    in->tof_sample_tick = 0u;
    in->tof_age_s = 0.0;
    in->ego_sample_tick = 0u;
    in->ego_age_s = 0.0;
    in->has_tof_sample_tick = 1u;
    in->ego[0] = 0.0f;
    in->ego[1] = 0.0f;
    in->ego[2] = 4.0f;
    in->ego[3] = 0.0f;
    in->goal_body_m[0] = 4.0f;
    in->goal_body_m[1] = 0.0f;
    /* Populate lower 4 rows (rows 4..7) with exact flat-floor returns. */
    double half_fov = cfg->field_of_view * 0.5;
    double step = -cfg->field_of_view / 7.0;
    for (size_t row = 4u; row < 8u; ++row) {
        double el = (row == 7u) ? (-half_fov) : (half_fov + (double)row * step);
        double floor_r = -cfg->tof_mount_height / sin(el);
        for (size_t col = 0u; col < 8u; ++col) {
            size_t cell = row * 8u + col;
            in->tof_valid[cell] = 1u;
            in->tof_m[cell] = (float)floor_r;
        }
    }
}

static void test_rules_engine(void) {
    mc_v0_rules_config cfg;
    mc_v0_rules_settings set;
    mc_v0_rules_config_default(&cfg);
    mc_v0_rules_settings_default(&set);
    cfg.noise_std = 0.0;
    cfg.latency_ticks = 0u;

    /* 1. Clear floor-only scene -> OK, blocked=0, sector=1 (centre), tier=3, 100-byte wire */
    static mc_v0_rules_input in;
    fill_floor_frame(&in, &cfg);
    mc_v0_decision dec = {0};
    check(mc_v0_rules_decide(&in, &cfg, &set, &dec) == MC_V0_RULES_OK, "rules_clear_call");
    check(dec.status == MC_V0_STATUS_OK &&
              dec.catalogue_version == MC_V0_RULES_CATALOGUE_VERSION &&
              dec.model_version == MC_V0_RULES_MODEL_VERSION &&
              dec.answer_mask == MC_V0_RULES_ANSWER_MASK &&
              dec.answers[0].selected == MC_V0_PATH_BLOCKED_FALSE &&
              dec.answers[1].selected == MC_V0_CLEAR_SECTOR_CENTRE &&
              dec.answers[2].selected == MC_V0_SPEED_TIER_3,
          "rules_clear_selections");
    uint8_t wire[MC_V0_MAX_FRAME_SIZE];
    size_t written = 0u;
    check(mc_v0_encode_decision(&dec, wire, sizeof(wire), &written) == MC_V0_ENCODE_OK &&
              written == 100u,
          "rules_clear_encode_100b");

    /* 2. Outer-column shoulder obstacle at 0.35 m -> blocked=1, tier=0 */
    fill_floor_frame(&in, &cfg);
    in.ego[0] = 0.6f;
    in.tof_valid[3u * 8u + 0u] = 1u;
    in.tof_m[3u * 8u + 0u] = 0.35f;
    check(mc_v0_rules_decide(&in, &cfg, &set, &dec) == MC_V0_RULES_OK &&
              dec.status == MC_V0_STATUS_OK &&
              dec.answers[0].selected == MC_V0_PATH_BLOCKED_TRUE &&
              dec.answers[2].selected == MC_V0_SPEED_TIER_0,
          "rules_outer_shoulder_blocked");

    /* 3. Turning reaction sweep: obstacle at (col 0, 0.50 m), age=0.20s */
    mc_v0_rules_config turn_cfg = cfg;
    turn_cfg.latency_ticks = 4u;
    mc_v0_rules_settings turn_set = set;
    turn_set.has_max_age_s = 1u;
    turn_set.max_age_s = 0.25;
    fill_floor_frame(&in, &turn_cfg);
    in.tick = 4u;
    in.time_s = 0.20;
    in.tof_sample_tick = 0u;
    in.tof_age_s = 0.20;
    in.ego_sample_tick = 4u;
    in.ego_age_s = 0.0;
    in.ego[0] = 0.6f;
    in.ego[1] = 1.5f;
    in.tof_valid[3u * 8u + 0u] = 1u;
    in.tof_m[3u * 8u + 0u] = 0.50f;
    mc_v0_decision turning = {0};
    check(mc_v0_rules_decide(&in, &turn_cfg, &turn_set, &turning) == MC_V0_RULES_OK &&
              turning.status == MC_V0_STATUS_OK &&
              turning.answers[0].selected == MC_V0_PATH_BLOCKED_TRUE,
          "rules_turning_reaction_blocked");
    in.ego[1] = 0.0f;
    mc_v0_decision straight = {0};
    check(mc_v0_rules_decide(&in, &turn_cfg, &turn_set, &straight) == MC_V0_RULES_OK &&
              straight.status == MC_V0_STATUS_OK &&
              straight.answers[0].selected == MC_V0_PATH_BLOCKED_FALSE,
          "rules_straight_reaction_clear");

    /* 4. Motion-registered shift catches stale close hit at 0.53 m */
    mc_v0_rules_config reg_cfg = cfg;
    reg_cfg.latency_ticks = 2u;
    fill_floor_frame(&in, &reg_cfg);
    in.tick = 3u;
    in.time_s = 0.15;
    in.tof_sample_tick = 0u;
    in.tof_age_s = 0.15;
    in.ego_sample_tick = 3u;
    in.ego_age_s = 0.0;
    in.ego[0] = 0.6f;
    in.tof_valid[3u * 8u + 3u] = 1u;
    in.tof_m[3u * 8u + 3u] = 0.53f;
    in.has_history = 1u;
    in.history_count = 8u;
    for (size_t s = 4u; s < 8u; ++s) {
        in.history_valid[s] = 1u;
        memcpy(in.history_ego[s], in.ego, sizeof(in.ego));
    }
    mc_v0_decision unreg = {0};
    mc_v0_decision reg = {0};
    mc_v0_rules_settings reg_set = set;
    reg_set.register_motion = 1u;
    check(mc_v0_rules_decide(&in, &reg_cfg, &set, &unreg) == MC_V0_RULES_OK &&
              unreg.status == MC_V0_STATUS_OK &&
              unreg.answers[0].selected == MC_V0_PATH_BLOCKED_FALSE,
          "rules_unregistered_clear");
    check(mc_v0_rules_decide(&in, &reg_cfg, &reg_set, &reg) == MC_V0_RULES_OK &&
              reg.status == MC_V0_STATUS_OK &&
              reg.answers[0].selected == MC_V0_PATH_BLOCKED_TRUE &&
              reg.answers[2].selected == MC_V0_SPEED_TIER_0,
          "rules_registered_blocked");

    /* 5. Stale and out-of-domain rejections + NULL argument guard */
    fill_floor_frame(&in, &cfg);
    in.tick = 2u;
    in.time_s = 0.10;
    in.tof_sample_tick = 0u;
    in.tof_age_s = 0.10;
    in.ego_sample_tick = 2u;
    in.ego_age_s = 0.0;
    check(mc_v0_rules_decide(&in, &cfg, &set, &dec) == MC_V0_RULES_OK &&
              dec.status == MC_V0_STATUS_REJECT_STALE_INPUT && dec.answer_mask == 0u,
          "rules_reject_stale");
    check(mc_v0_encode_decision(&dec, wire, sizeof(wire), &written) == MC_V0_ENCODE_OK &&
              written == 36u,
          "rules_reject_stale_encode_36b");

    fill_floor_frame(&in, &cfg);
    in.ego[0] = NAN;
    check(mc_v0_rules_decide(&in, &cfg, &set, &dec) == MC_V0_RULES_OK &&
              dec.status == MC_V0_STATUS_REJECT_OUT_OF_DOMAIN && dec.answer_mask == 0u,
          "rules_reject_nan_ego");
    check(mc_v0_rules_decide(NULL, &cfg, &set, &dec) == MC_V0_ERROR_ARGUMENT,
          "rules_reject_null_input");

    /* 6. Noise-aware floor band: noisy floor perturbation accepted, true cliff rejected */
    mc_v0_rules_config noisy_cfg = cfg;
    noisy_cfg.noise_std = 0.06;
    noisy_cfg.latency_ticks = 0u;
    fill_floor_frame(&in, &noisy_cfg);
    /* Row 7 floor_r ~= 0.392 m; +0.16 m perturbation gives height ~= -0.061 m
     * (below fixed 0.03 m, but within 4.5 * 0.06 * 0.3827 ~= 0.103 m band).
     */
    in.tof_m[7u * 8u + 3u] += 0.16f;
    in.tof_m[7u * 8u + 4u] -= 0.16f;
    check(mc_v0_rules_decide(&in, &noisy_cfg, &set, &dec) == MC_V0_RULES_OK &&
              dec.status == MC_V0_STATUS_OK &&
              dec.answers[0].selected == MC_V0_PATH_BLOCKED_FALSE &&
              dec.answers[1].selected == MC_V0_CLEAR_SECTOR_CENTRE,
          "rules_noisy_floor_band_tolerated");
    /* True cliff drop-off (1.0 m -> height ~= -0.233 m) must still reject OOD */
    in.tof_m[7u * 8u + 0u] = 1.0f;
    check(mc_v0_rules_decide(&in, &noisy_cfg, &set, &dec) == MC_V0_RULES_OK &&
              dec.status == MC_V0_STATUS_REJECT_OUT_OF_DOMAIN && dec.answer_mask == 0u,
          "rules_noisy_true_cliff_rejected");

    /* 7. Delayed-odometry blind-spot projection blocks turning back into rotated flank */
    mc_v0_rules_config lag_cfg = cfg;
    lag_cfg.noise_std = 0.0;
    lag_cfg.latency_ticks = 2u;
    lag_cfg.odometry_latency_ticks = 2u;
    fill_floor_frame(&in, &lag_cfg);
    in.tick = 10u;
    in.time_s = 0.50;
    in.tof_sample_tick = 8u;
    in.tof_age_s = 0.10;
    in.ego_sample_tick = 8u;
    in.ego_age_s = 0.10;
    /* Goal lies to the right; rover pivoted left over earlier ticks then stopped turning */
    in.ego[0] = 0.0f;
    in.ego[1] = 0.0f;
    in.ego[2] = 2.0f;
    in.ego[3] = -2.0f;
    in.goal_body_m[0] = 2.0f;
    in.goal_body_m[1] = -2.0f;
    in.has_history = 1u;
    in.history_count = 8u;
    const float pivot_ego[4] = {0.0f, 1.5f, 2.0f, -2.0f};
    for (size_t s = 0u; s < 8u; ++s) {
        in.history_valid[s] = 1u;
        memcpy(in.history_ego[s], (s < 7u) ? pivot_ego : in.ego, sizeof(in.ego));
        memcpy(in.history_tof_m[s], in.tof_m, sizeof(in.tof_m));
        memcpy(in.history_tof_valid[s], in.tof_valid, sizeof(in.tof_valid));
    }
    /* Earlier ToF frame at slot 3 (captured at slot 1) saw close obstacle on right edge */
    in.history_tof_valid[3][3u * 8u + 7u] = 1u;
    in.history_tof_m[3][3u * 8u + 7u] = 0.35f;
    check(mc_v0_rules_decide(&in, &lag_cfg, &set, &dec) == MC_V0_RULES_OK &&
              dec.status == MC_V0_STATUS_OK &&
              dec.answers[1].selected != MC_V0_CLEAR_SECTOR_RIGHT,
          "rules_delayed_odom_blindspot_blocks_flank_turn");
    /* Without history on the identical frame, RIGHT would be chosen toward the goal */
    in.has_history = 0u;
    check(mc_v0_rules_decide(&in, &lag_cfg, &set, &dec) == MC_V0_RULES_OK &&
              dec.status == MC_V0_STATUS_OK &&
              dec.answers[1].selected == MC_V0_CLEAR_SECTOR_RIGHT,
          "rules_delayed_odom_without_history_turns_right");
}

static void encode_rules_selection(uint32_t seq, uint32_t ts_us,
                                   uint8_t blocked, uint8_t sector, uint8_t tier,
                                   uint8_t *wire, size_t *written) {
    mc_v0_decision dec = {0};
    dec.sequence = seq;
    dec.timestamp_us = ts_us;
    dec.status = MC_V0_STATUS_OK;
    dec.model_version = MC_V0_RULES_MODEL_VERSION;
    dec.catalogue_version = MC_V0_RULES_CATALOGUE_VERSION;
    dec.answer_mask = MC_V0_RULES_ANSWER_MASK;

    static const uint8_t types[3] = {MC_V0_TYPE_NOUL, MC_V0_TYPE_CHOICE, MC_V0_TYPE_SCORE};
    static const uint8_t counts[3] = {2u, 4u, 4u};
    const uint8_t sel[3] = {blocked, sector, tier};
    for (size_t q = 0u; q < 3u; ++q) {
        dec.answers[q].question_id = (uint8_t)(q + 1u);
        dec.answers[q].answer_type = types[q];
        dec.answers[q].selected = sel[q];
        dec.answers[q].option_count = counts[q];
        dec.answers[q].probabilities[sel[q]] = 1.0f;
    }
    check(mc_v0_encode_decision(&dec, wire, MC_V0_MAX_FRAME_SIZE, written) == MC_V0_ENCODE_OK &&
              *written == 100u,
          "helper_encode_rules_selection");
}

static void test_host_action_wire_consumer(void) {
    mc_v0_rules_config cfg;
    mc_v0_rules_settings set;
    mc_v0_rules_config_default(&cfg);
    mc_v0_rules_settings_default(&set);

    /* 1. End-to-end C11 loop: state -> rules_decide -> encode -> host_action */
    static mc_v0_rules_input in;
    mc_v0_rules_config clear_cfg = cfg;
    clear_cfg.noise_std = 0.0;
    clear_cfg.latency_ticks = 0u;
    fill_floor_frame(&in, &clear_cfg);
    in.tick = 10u;
    in.time_s = 0.50;
    in.tof_sample_tick = 10u;
    in.tof_age_s = 0.0;
    in.ego_sample_tick = 10u;
    in.ego_age_s = 0.0;

    mc_v0_state st = {0};
    st.sequence = 10u;
    st.timestamp_us = 500000u;
    st.validity = 7u;
    st.task_id = MC_V0_TASK_GOAL_REACHING;
    st.ages_us[0] = 0u;
    st.ages_us[1] = 0u;
    st.ages_us[2] = 0u;
    st.ages_us[3] = MC_V0_UNKNOWN_AGE_US;
    st.ages_us[4] = MC_V0_UNKNOWN_AGE_US;
    st.goal_m[0] = 4.0f;
    st.goal_m[1] = 0.0f;

    uint8_t state_wire[MC_V0_STATE_FRAME_SIZE];
    uint8_t dec_wire[MC_V0_MAX_FRAME_SIZE];
    size_t state_len = 0u;
    size_t dec_len = 0u;
    check(mc_v0_encode_state(&st, state_wire, sizeof(state_wire), &state_len) == MC_V0_ENCODE_OK,
          "host_e2e_encode_state");
    mc_v0_decision dec = {0};
    check(mc_v0_rules_decide(&in, &clear_cfg, &set, &dec) == MC_V0_RULES_OK &&
              dec.status == MC_V0_STATUS_OK,
          "host_e2e_decide");
    check(mc_v0_encode_decision(&dec, dec_wire, sizeof(dec_wire), &dec_len) == MC_V0_ENCODE_OK,
          "host_e2e_encode_decision");

    mc_v0_host_action act = {0};
    check(mc_v0_rules_host_action(state_wire, state_len, dec_wire, dec_len, &clear_cfg, &set,
                                  &act) == MC_V0_RULES_OK &&
              act.admitted == 1u &&
              fabs(act.speed_m_s - 0.6) <= 1e-12 &&
              fabs(act.turn_rate_rad_s) <= 1e-12,
          "host_e2e_clear_full_speed");

    /* 2. Side-sector speed cap (sector=RIGHT, tier=3 -> speed=0.4, turn=-1.5) */
    encode_rules_selection(10u, 500000u, 0u, MC_V0_CLEAR_SECTOR_RIGHT, 3u, dec_wire, &dec_len);
    check(mc_v0_rules_host_action(state_wire, state_len, dec_wire, dec_len, &cfg, &set, &act) ==
                  MC_V0_RULES_OK &&
              act.admitted == 1u &&
              fabs(act.speed_m_s - 0.4) <= 1e-12 &&
              fabs(act.turn_rate_rad_s + 1.5) <= 1e-12,
          "host_side_sector_cap");

    /* 3. Tier-0 in-place pivot (sector=LEFT, tier=0 -> speed=0.0, turn=+1.5) */
    encode_rules_selection(10u, 500000u, 0u, MC_V0_CLEAR_SECTOR_LEFT, 0u, dec_wire, &dec_len);
    check(mc_v0_rules_host_action(state_wire, state_len, dec_wire, dec_len, &cfg, &set, &act) ==
                  MC_V0_RULES_OK &&
              act.admitted == 1u &&
              act.speed_m_s == 0.0 &&
              fabs(act.turn_rate_rad_s - 1.5) <= 1e-12,
          "host_tier0_pivot");

    /* 4. Centre straight-hold when |bearing| > fov/6 (goal at -0.6 rad) */
    mc_v0_state off_st = st;
    off_st.goal_m[0] = (float)(3.0 * cos(-0.6));
    off_st.goal_m[1] = (float)(3.0 * sin(-0.6));
    check(mc_v0_encode_state(&off_st, state_wire, sizeof(state_wire), &state_len) ==
              MC_V0_ENCODE_OK,
          "host_off_bearing_encode_state");
    encode_rules_selection(10u, 500000u, 0u, MC_V0_CLEAR_SECTOR_CENTRE, 3u, dec_wire, &dec_len);
    check(mc_v0_rules_host_action(state_wire, state_len, dec_wire, dec_len, &cfg, &set, &act) ==
                  MC_V0_RULES_OK &&
              act.admitted == 1u &&
              fabs(act.speed_m_s - 0.6) <= 1e-12 &&
              act.turn_rate_rad_s == 0.0,
          "host_centre_straight_hold");

    /* 5. Fail-closed wire safety gates */
    /* 5a. NULL decision frame (absence) -> braking */
    check(mc_v0_rules_host_action(state_wire, state_len, NULL, 0u, &cfg, &set, &act) ==
                  MC_V0_RULES_OK &&
              act.admitted == 0u && act.speed_m_s == 0.0 && act.turn_rate_rad_s == 0.0,
          "host_null_decision_brakes");

    /* 5b. CRC-corrupted decision -> braking */
    dec_wire[dec_len - 1u] ^= 0x01u;
    check(mc_v0_rules_host_action(state_wire, state_len, dec_wire, dec_len, &cfg, &set, &act) ==
                  MC_V0_RULES_OK &&
              act.admitted == 0u && act.speed_m_s == 0.0 && act.turn_rate_rad_s == 0.0,
          "host_bad_crc_brakes");

    /* 5c. Catalogue 0 rejected even with matching sequence/timestamp */
    check(mc_v0_rules_host_action(k_state_missing_health, sizeof(k_state_missing_health),
                                  k_decision_ok_synthetic, sizeof(k_decision_ok_synthetic),
                                  &cfg, &set, &act) == MC_V0_RULES_OK &&
              act.admitted == 0u && act.speed_m_s == 0.0 && act.turn_rate_rad_s == 0.0,
          "host_cat0_rejected");

    /* 5d. Sequence mismatch -> braking */
    check(mc_v0_encode_state(&st, state_wire, sizeof(state_wire), &state_len) == MC_V0_ENCODE_OK,
          "host_reencode_state");
    encode_rules_selection(11u, 500000u, 0u, MC_V0_CLEAR_SECTOR_CENTRE, 3u, dec_wire, &dec_len);
    check(mc_v0_rules_host_action(state_wire, state_len, dec_wire, dec_len, &cfg, &set, &act) ==
                  MC_V0_RULES_OK &&
              act.admitted == 0u && act.speed_m_s == 0.0 && act.turn_rate_rad_s == 0.0,
          "host_seq_mismatch_brakes");

    /* 5e. Stale host age (> 0.15 s) -> braking */
    mc_v0_state stale_st = st;
    stale_st.ages_us[0] = 200000u;
    check(mc_v0_encode_state(&stale_st, state_wire, sizeof(state_wire), &state_len) ==
              MC_V0_ENCODE_OK,
          "host_encode_stale_state");
    encode_rules_selection(10u, 500000u, 0u, MC_V0_CLEAR_SECTOR_CENTRE, 3u, dec_wire, &dec_len);
    check(mc_v0_rules_host_action(state_wire, state_len, dec_wire, dec_len, &cfg, &set, &act) ==
                  MC_V0_RULES_OK &&
              act.admitted == 0u && act.speed_m_s == 0.0 && act.turn_rate_rad_s == 0.0,
          "host_stale_age_brakes");

    /* 5f. Sector NONE -> braking */
    check(mc_v0_encode_state(&st, state_wire, sizeof(state_wire), &state_len) == MC_V0_ENCODE_OK,
          "host_reencode_state_2");
    encode_rules_selection(10u, 500000u, 0u, MC_V0_CLEAR_SECTOR_NONE, 3u, dec_wire, &dec_len);
    check(mc_v0_rules_host_action(state_wire, state_len, dec_wire, dec_len, &cfg, &set, &act) ==
                  MC_V0_RULES_OK &&
              act.admitted == 0u && act.speed_m_s == 0.0 && act.turn_rate_rad_s == 0.0,
          "host_sector_none_brakes");

    /* 5g. Missing validity bits (k_state_unknown) -> braking */
    encode_rules_selection(0u, 0u, 0u, MC_V0_CLEAR_SECTOR_CENTRE, 3u, dec_wire, &dec_len);
    check(mc_v0_rules_host_action(k_state_unknown, sizeof(k_state_unknown), dec_wire, dec_len,
                                  &cfg, &set, &act) == MC_V0_RULES_OK &&
              act.admitted == 0u && act.speed_m_s == 0.0 && act.turn_rate_rad_s == 0.0,
          "host_missing_validity_brakes");

    /* 5h. Invalid config/NULL output returns MC_V0_ERROR_ARGUMENT without mutating sentinel */
    mc_v0_host_action sentinel = {1.25, -0.75, 1u};
    mc_v0_rules_config bad_cfg = cfg;
    bad_cfg.dt = 0.0;
    check(mc_v0_rules_host_action(state_wire, state_len, dec_wire, dec_len, &bad_cfg, &set,
                                  &sentinel) == MC_V0_ERROR_ARGUMENT &&
              sentinel.speed_m_s == 1.25 && sentinel.turn_rate_rad_s == -0.75 &&
              sentinel.admitted == 1u,
          "host_bad_cfg_no_mutate");
    check(mc_v0_rules_host_action(state_wire, state_len, dec_wire, dec_len, &cfg, &set, NULL) ==
              MC_V0_ERROR_ARGUMENT,
          "host_null_output_err");
}

static void test_rules_flank_memory(void) {
    mc_v0_rules_config cfg;
    mc_v0_rules_settings set;
    mc_v0_rules_config_default(&cfg);
    mc_v0_rules_settings_default(&set);
    cfg.noise_std = 0.0;
    cfg.latency_ticks = 0u;

    static mc_v0_rules_input in;
    static mc_v0_rules_memory mem;
    mc_v0_rules_memory_reset(&mem);

    /* Tick 0: see close obstacle on right edge (col 7, 0.35 m), no history buffer. */
    fill_floor_frame(&in, &cfg);
    in.ego[2] = 2.0f;
    in.ego[3] = -2.0f;
    in.goal_body_m[0] = 2.0f;
    in.goal_body_m[1] = -2.0f;
    in.tof_valid[3u * 8u + 7u] = 1u;
    in.tof_m[3u * 8u + 7u] = 0.35f;

    mc_v0_decision dec = {0};
    check(mc_v0_rules_decide_with_memory(&in, &cfg, &set, &mem, &dec) == MC_V0_RULES_OK &&
              dec.status == MC_V0_STATUS_OK && mem.initialized == 1u && mem.count == 1u &&
              mem.last_tick == 0u && mem.last_ref_tick == 0u,
          "mem_tick0_ingest");

    /* Ticks 1..3: pivot left (w=+1.5) so obstacle rotates past -22.5 deg into right blind spot. */
    for (uint32_t t = 1u; t <= 3u; ++t) {
        fill_floor_frame(&in, &cfg);
        in.tick = t;
        in.time_s = (double)t * cfg.dt;
        in.tof_sample_tick = t;
        in.ego_sample_tick = t;
        in.ego[0] = 0.0f;
        in.ego[1] = 1.5f;
        in.ego[2] = 2.0f;
        in.ego[3] = -2.0f;
        in.goal_body_m[0] = 2.0f;
        in.goal_body_m[1] = -2.0f;
        check(mc_v0_rules_decide_with_memory(&in, &cfg, &set, &mem, &dec) == MC_V0_RULES_OK &&
                  dec.status == MC_V0_STATUS_OK && mem.count == 1u,
              "mem_pivot_retain");
    }

    /* Ticks 4..12: hold still beyond the 8-tick history window; flank memory still blocks RIGHT. */
    for (uint32_t t = 4u; t <= 12u; ++t) {
        fill_floor_frame(&in, &cfg);
        in.tick = t;
        in.time_s = (double)t * cfg.dt;
        in.tof_sample_tick = t;
        in.ego_sample_tick = t;
        in.ego[0] = 0.0f;
        in.ego[1] = 0.0f;
        in.ego[2] = 2.0f;
        in.ego[3] = -2.0f;
        in.goal_body_m[0] = 2.0f;
        in.goal_body_m[1] = -2.0f;
        check(mc_v0_rules_decide_with_memory(&in, &cfg, &set, &mem, &dec) == MC_V0_RULES_OK &&
                  dec.status == MC_V0_STATUS_OK,
              "mem_hold_step");
    }
    check(mem.count == 1u && dec.answers[1].selected != MC_V0_CLEAR_SECTOR_RIGHT,
          "mem_tick12_blocks_right_beyond_history");

    /* Control: stateless call on identical tick-12 frame chooses RIGHT toward goal. */
    mc_v0_decision stateless = {0};
    check(mc_v0_rules_decide(&in, &cfg, &set, &stateless) == MC_V0_RULES_OK &&
              stateless.status == MC_V0_STATUS_OK &&
              stateless.answers[1].selected == MC_V0_CLEAR_SECTOR_RIGHT,
          "mem_tick12_stateless_turns_right");

    /* Rejected frame (NaN ego) must not mutate memory. */
    in.tick = 13u;
    in.time_s = 13.0 * cfg.dt;
    in.tof_sample_tick = 13u;
    in.ego_sample_tick = 13u;
    in.ego[0] = NAN;
    check(mc_v0_rules_decide_with_memory(&in, &cfg, &set, &mem, &dec) == MC_V0_RULES_OK &&
              dec.status == MC_V0_STATUS_REJECT_OUT_OF_DOMAIN &&
              mem.count == 1u && mem.last_tick == 12u,
          "mem_reject_no_mutate");

    /* Advance through exact TTL boundary: tick TTL retains, tick TTL+1 expires. */
    for (uint32_t t = 13u; t <= MC_V0_RULES_MEMORY_TTL_TICKS; ++t) {
        fill_floor_frame(&in, &cfg);
        in.tick = t;
        in.time_s = (double)t * cfg.dt;
        in.tof_sample_tick = t;
        in.ego_sample_tick = t;
        in.ego[2] = 2.0f;
        in.ego[3] = -2.0f;
        in.goal_body_m[0] = 2.0f;
        in.goal_body_m[1] = -2.0f;
        check(mc_v0_rules_decide_with_memory(&in, &cfg, &set, &mem, &dec) == MC_V0_RULES_OK &&
                  dec.status == MC_V0_STATUS_OK,
              "mem_ttl_step");
    }
    check(mem.count == 1u && dec.answers[1].selected != MC_V0_CLEAR_SECTOR_RIGHT,
          "mem_ttl_boundary_still_active");

    uint32_t expire_tick = MC_V0_RULES_MEMORY_TTL_TICKS + 1u;
    fill_floor_frame(&in, &cfg);
    in.tick = expire_tick;
    in.time_s = (double)expire_tick * cfg.dt;
    in.tof_sample_tick = expire_tick;
    in.ego_sample_tick = expire_tick;
    in.ego[2] = 2.0f;
    in.ego[3] = -2.0f;
    in.goal_body_m[0] = 2.0f;
    in.goal_body_m[1] = -2.0f;
    check(mc_v0_rules_decide_with_memory(&in, &cfg, &set, &mem, &dec) == MC_V0_RULES_OK &&
              dec.status == MC_V0_STATUS_OK && mem.count == 0u &&
              dec.answers[1].selected == MC_V0_CLEAR_SECTOR_RIGHT,
          "mem_ttl_expired_allows_right");
}

static void test_rules_flank_tracker_and_packer(void) {
    mc_v0_rules_config cfg;
    mc_v0_rules_settings set;
    mc_v0_rules_config_default(&cfg);
    mc_v0_rules_settings_default(&set);
    cfg.noise_std = 0.0;
    cfg.latency_ticks = 0u;

    static mc_v0_rules_input in;
    static mc_v0_rules_memory mem;
    static float packed[MC_V0_ROVER_HISTORY_FLANK_INPUTS];
    float summary[MC_V0_FLANK_BINS];
    mc_v0_rules_memory_reset(&mem);

    /* Tick 0: close obstacle on right edge (col 7, 0.35 m). Summary precedes ingest -> all 0. */
    fill_floor_frame(&in, &cfg);
    in.tof_valid[3u * 8u + 7u] = 1u;
    in.tof_m[3u * 8u + 7u] = 0.35f;
    check(mc_v0_rules_flank_update(&in, &cfg, &set, &mem, summary) == MC_V0_RULES_OK &&
              mem.initialized == 1u && mem.count == 1u &&
              summary[0] == 0.0f && summary[4] == 0.0f && summary[7] == 0.0f,
          "flank_tick0_zero_before_ingest");

    /* Tick 1: pivot left (w=+1.5) -> obstacle rotates past -22.5 deg into right-front bin [4] + hull [7]. */
    fill_floor_frame(&in, &cfg);
    in.tick = 1u;
    in.time_s = cfg.dt;
    in.tof_sample_tick = 1u;
    in.ego_sample_tick = 1u;
    in.ego[1] = 1.5f;
    check(mc_v0_rules_flank_update(&in, &cfg, &set, &mem, summary) == MC_V0_RULES_OK &&
              mem.count == 1u &&
              summary[4] > 0.75f && summary[4] < 0.82f &&
              summary[7] > 0.80f && summary[7] < 0.86f &&
              summary[0] == 0.0f && summary[1] == 0.0f && summary[2] == 0.0f &&
              summary[3] == 0.0f && summary[5] == 0.0f && summary[6] == 0.0f,
          "flank_tick1_right_front_and_hull");

    /* Ticks 2..8: continue pivoting left past -55 deg -> obstacle moves into right-mid bin [5]. */
    for (uint32_t t = 2u; t <= 8u; ++t) {
        fill_floor_frame(&in, &cfg);
        in.tick = t;
        in.time_s = (double)t * cfg.dt;
        in.tof_sample_tick = t;
        in.ego_sample_tick = t;
        in.ego[1] = 1.5f;
        check(mc_v0_rules_flank_update(&in, &cfg, &set, &mem, summary) == MC_V0_RULES_OK,
              "flank_pivot_step");
    }
    check(mem.count == 1u && summary[4] == 0.0f &&
              summary[5] > 0.75f && summary[5] < 0.82f &&
              summary[7] > 0.80f && summary[7] < 0.86f,
          "flank_tick8_right_mid_transition");

    /* Pack 269-float history_flank vector on tick 9 with a 2-slot history window. */
    fill_floor_frame(&in, &cfg);
    in.tick = 9u;
    in.time_s = 9.0 * cfg.dt;
    in.tof_sample_tick = 9u;
    in.tof_age_s = 0.25;
    in.ego_sample_tick = 9u;
    in.ego[0] = 0.4f;
    in.ego[1] = 0.0f;
    in.ego[2] = 1.5f;
    in.ego[3] = -0.5f;
    in.tof_valid[0] = 1u;
    in.tof_m[0] = 2.0f;
    in.has_history = 1u;
    in.history_count = MC_V0_RULES_HISTORY_TICKS;
    in.history_valid[6] = 1u;
    in.history_valid[7] = 1u;
    for (size_t k = 0u; k < 4u; ++k) {
        in.history_ego[6][k] = in.ego[k];
        in.history_ego[7][k] = in.ego[k];
    }
    for (size_t cell = 0u; cell < MC_V0_RULES_GRID_CELLS; ++cell) {
        in.history_tof_valid[6][cell] = in.tof_valid[cell];
        in.history_tof_m[6][cell] = in.tof_m[cell];
        in.history_tof_valid[7][cell] = in.tof_valid[cell];
        in.history_tof_m[7][cell] = in.tof_m[cell];
    }
    in.history_tof_valid[6][0] = 1u;
    in.history_tof_m[6][0] = 1.0f;

    check(mc_v0_rules_pack_history_flank(&in, &cfg, &set, &mem, packed,
                                         MC_V0_ROVER_HISTORY_FLANK_INPUTS) == MC_V0_RULES_OK &&
              fabsf(packed[0] - 0.5f) < 1e-6f &&
              packed[64] == 1.0f &&
              fabsf(packed[128] - 0.25f) < 1e-6f &&
              fabsf(packed[192] - 0.25f) < 1e-6f &&
              fabsf(packed[256] - 0.4f) < 1e-6f &&
              fabsf(packed[258] - 1.5f) < 1e-6f &&
              fabsf(packed[260] - 0.5f) < 1e-6f &&
              packed[261 + 5] > 0.75f && packed[261 + 7] > 0.80f,
          "flank_pack_269_golden");

    /* Negative guards: short cap, NULL args, non-finite ego do not mutate memory. */
    uint32_t saved_tick = mem.last_tick;
    uint32_t saved_count = mem.count;
    check(mc_v0_rules_pack_history_flank(&in, &cfg, &set, &mem, packed,
                                         MC_V0_ROVER_HISTORY_FLANK_INPUTS - 1u) ==
                  MC_V0_ERROR_LENGTH &&
              mem.last_tick == saved_tick && mem.count == saved_count,
          "flank_pack_short_cap_guard");
    check(mc_v0_rules_flank_update(NULL, &cfg, &set, &mem, summary) == MC_V0_ERROR_ARGUMENT &&
              mc_v0_rules_flank_update(&in, &cfg, &set, &mem, NULL) == MC_V0_ERROR_ARGUMENT,
          "flank_null_arg_guard");
    in.tick = 10u;
    in.ego[0] = NAN;
    check(mc_v0_rules_pack_history_flank(&in, &cfg, &set, &mem, packed,
                                         MC_V0_ROVER_HISTORY_FLANK_INPUTS) ==
                  MC_V0_ERROR_DECISION &&
              mem.last_tick == saved_tick && mem.count == saved_count,
          "flank_pack_nan_ego_guard");
    check(mc_v0_rules_flank_update(&in, &cfg, &set, &mem, summary) == MC_V0_RULES_OK &&
              summary[5] == 0.0f && mem.last_tick == saved_tick && mem.count == saved_count,
          "flank_update_nan_ego_zero_no_mutate");
}

typedef struct {
    float values[2];
    mc_v0_result status;
    uint32_t *call_count;
} mock_npu_ctx;

static mc_v0_result mock_npu_trunk(const void *trunk_ctx, const float *inputs,
                                   size_t input_count, mc_nn_workspace *ws,
                                   float *features_out, size_t feature_cap) {
    (void)inputs;
    (void)input_count;
    (void)ws;
    const mock_npu_ctx *ctx = (const mock_npu_ctx *)trunk_ctx;
    if (ctx == NULL || feature_cap < 2u) {
        return MC_V0_ERROR_ARGUMENT;
    }
    if (ctx->call_count != NULL) {
        ++(*ctx->call_count);
    }
    if (ctx->status != MC_NN_OK) {
        return ctx->status;
    }
    features_out[0] = ctx->values[0];
    features_out[1] = ctx->values[1];
    return MC_NN_OK;
}

static void test_nn_trunk_and_infer(void) {
    /* Exact-arithmetic dual-branch conv2d_mlp:
     * grid (1, 2, 2) + aux (2) -> Conv2D(1->2, 1x1, ReLU) -> DWConv2D(2, 3x3, pad=1)
     * -> AvgPool2D(2x2, ties-to-even 1.5->2) -> aux concat (4) -> Linear(4->2, ReLU)
     * -> 4 typed heads (NOUL, CHOICE-4, SCORE-4, CHOICE-5) + 128 B wire round-trip.
     */
    static const int8_t l0_w[2] = {INT8_C(2), INT8_C(-2)};
    static const int32_t l0_b[2] = {INT32_C(0), INT32_C(2)};
    static const float l0_m[2] = {1.0f, 1.0f};

    static const int8_t l1_w[18] = {
        INT8_C(0), INT8_C(0), INT8_C(0), INT8_C(0), INT8_C(1), INT8_C(1),
        INT8_C(0), INT8_C(0), INT8_C(0), INT8_C(0), INT8_C(0), INT8_C(0),
        INT8_C(0), INT8_C(1), INT8_C(0), INT8_C(0), INT8_C(0), INT8_C(0),
    };
    static const int32_t l1_b[2] = {INT32_C(0), INT32_C(0)};
    static const float l1_m[2] = {1.0f, 1.0f};

    static const int8_t l3_w[8] = {
        INT8_C(1), INT8_C(1), INT8_C(1), INT8_C(0),
        INT8_C(0), INT8_C(0), INT8_C(1), INT8_C(2),
    };
    static const int32_t l3_b[2] = {INT32_C(0), INT32_C(0)};
    static const float l3_m[2] = {2.0f, 2.0f};

    static const float h0_w[2] = {1.0f, 0.0f};
    static const float h0_b[1] = {0.0f};
    static const float h1_w[8] = {0.0f, 0.0f, 1.0f, 0.0f, 0.0f, 0.0f, 0.0f, 0.0f};
    static const float h1_b[4] = {0.0f, 0.0f, 0.0f, 0.0f};
    static const float h2_w[8] = {0.0f, 0.0f, 0.0f, 0.0f, 0.0f, 0.0f, 1.0f, 0.0f};
    static const float h2_b[4] = {0.0f, 0.0f, 0.0f, 0.0f};
    static const float h3_w[10] = {
        0.0f, 0.0f, 0.0f, 0.0f, 1.0f, 0.0f, 0.0f, 0.0f, 0.0f, 0.0f,
    };
    static const float h3_b[5] = {0.0f, 0.0f, 0.0f, 0.0f, 0.0f};

    static const mc_nn_layer_desc layers[4] = {
        {
            .op = MC_NN_OP_CONV2D,
            .activation = MC_NN_ACT_RELU,
            .in_c = 1u, .in_h = 2u, .in_w = 2u,
            .out_c = 2u, .out_h = 2u, .out_w = 2u,
            .k_h = 1u, .k_w = 1u, .stride_h = 1u, .stride_w = 1u,
            .pad_h = 0u, .pad_w = 0u, .groups = 1u,
            .in_zero_point = INT8_C(0), .out_zero_point = (int8_t)(-128),
            .in_scale = 0.5f, .out_scale = 0.5f,
            .weights = l0_w, .weight_count = 2u,
            .biases = l0_b, .bias_count = 2u,
            .out_multipliers = l0_m, .multiplier_count = 2u,
        },
        {
            .op = MC_NN_OP_CONV2D,
            .activation = MC_NN_ACT_NONE,
            .in_c = 2u, .in_h = 2u, .in_w = 2u,
            .out_c = 2u, .out_h = 2u, .out_w = 2u,
            .k_h = 3u, .k_w = 3u, .stride_h = 1u, .stride_w = 1u,
            .pad_h = 1u, .pad_w = 1u, .groups = 2u,
            .in_zero_point = (int8_t)(-128), .out_zero_point = INT8_C(0),
            .in_scale = 0.5f, .out_scale = 0.5f,
            .weights = l1_w, .weight_count = 18u,
            .biases = l1_b, .bias_count = 2u,
            .out_multipliers = l1_m, .multiplier_count = 2u,
        },
        {
            .op = MC_NN_OP_AVGPOOL2D,
            .activation = MC_NN_ACT_NONE,
            .in_c = 2u, .in_h = 2u, .in_w = 2u,
            .out_c = 2u, .out_h = 1u, .out_w = 1u,
            .k_h = 2u, .k_w = 2u, .stride_h = 2u, .stride_w = 2u,
            .pad_h = 0u, .pad_w = 0u, .groups = 0u,
            .in_zero_point = INT8_C(0), .out_zero_point = INT8_C(0),
            .in_scale = 0.5f, .out_scale = 0.5f,
            .weights = NULL, .weight_count = 0u,
            .biases = NULL, .bias_count = 0u,
            .out_multipliers = NULL, .multiplier_count = 0u,
        },
        {
            .op = MC_NN_OP_LINEAR,
            .activation = MC_NN_ACT_RELU,
            .in_c = 4u, .in_h = 1u, .in_w = 1u,
            .out_c = 2u, .out_h = 1u, .out_w = 1u,
            .k_h = 0u, .k_w = 0u, .stride_h = 0u, .stride_w = 0u,
            .pad_h = 0u, .pad_w = 0u, .groups = 0u,
            .in_zero_point = INT8_C(0), .out_zero_point = (int8_t)(-128),
            .in_scale = 0.5f, .out_scale = 0.25f,
            .weights = l3_w, .weight_count = 8u,
            .biases = l3_b, .bias_count = 2u,
            .out_multipliers = l3_m, .multiplier_count = 2u,
        },
    };

    static const mc_nn_head_desc heads[4] = {
        {1u, MC_V0_TYPE_NOUL, 2u, 0u, h0_w, 2u, h0_b, 1u},
        {2u, MC_V0_TYPE_CHOICE, 4u, 0u, h1_w, 8u, h1_b, 4u},
        {3u, MC_V0_TYPE_SCORE, 4u, 0u, h2_w, 8u, h2_b, 4u},
        {4u, MC_V0_TYPE_CHOICE, 5u, 0u, h3_w, 10u, h3_b, 5u},
    };

    static const mc_nn_model_desc model = {
        .abi_version = MC_NN_ABI_VERSION,
        .model_version = 1u,
        .catalogue_version = MC_V0_CATALOGUE_VERSION,
        .input_count = 6u,
        .grid_count = 4u,
        .aux_count = 2u,
        .feature_count = 2u,
        .layer_count = 4u,
        .spatial_layer_count = 3u,
        .head_count = 4u,
        .input_zero_point = INT8_C(0),
        .aux_zero_point = INT8_C(0),
        .feature_zero_point = (int8_t)(-128),
        ._pad = 0u,
        .input_scale = 0.5f,
        .aux_scale = 0.5f,
        .feature_scale = 0.25f,
        .input_mean = NULL,
        .input_inv_std = NULL,
        .layers = layers,
        .heads = heads,
        .required_arena_bytes = 16u,
    };

    check(mc_nn_validate_model(&model) == MC_NN_OK, "nn_validate_model_ok");

    int8_t arena[16] = {0};
    float features[2] = {0.0f, 0.0f};
    mc_nn_workspace ws = {arena, sizeof(arena), features, 2u};
    const float inputs[6] = {1.0f, -0.5f, 2.0f, 0.0f, 1.0f, -1.0f};
    mc_v0_answer answers[4];
    memset(answers, 0, sizeof(answers));

    check(mc_nn_infer(&model, NULL, NULL, inputs, 6u, &ws, answers, 4u) == MC_NN_OK,
          "nn_infer_cpu_ok");
    /* layer_count=4 (even) -> final int8_t output sits in arena[0..1] == {-114, -128}. */
    check(arena[0] == (int8_t)(-114) && arena[1] == (int8_t)(-128),
          "nn_trunk_cpu_exact_int8_0lsb");
    check(features[0] == 3.5f && features[1] == 0.0f, "nn_trunk_cpu_exact_features");
    check(answers[0].selected == 1u && answers[0].confidence == -1.0f &&
              answers[0].probabilities[1] > 0.97f &&
              answers[1].selected == 1u && answers[1].confidence > 0.85f &&
              answers[2].selected == 3u && answers[2].confidence > 0.85f &&
              answers[3].selected == 2u && answers[3].confidence > 0.80f,
          "nn_infer_cpu_typed_heads");

    /* Encode/decode full 128-byte protocol v0 decision wire frame. */
    mc_v0_decision dec = {0};
    dec.sequence = 7u;
    dec.timestamp_us = 350000u;
    dec.latency_us = 500u;
    dec.status = MC_V0_STATUS_OK;
    dec.model_version = model.model_version;
    dec.catalogue_version = model.catalogue_version;
    dec.answer_mask = 15u;
    memcpy(dec.answers, answers, sizeof(answers));
    uint8_t wire[MC_V0_MAX_FRAME_SIZE];
    size_t written = 0u;
    mc_v0_decision roundtrip = {0};
    check(mc_v0_encode_decision(&dec, wire, sizeof(wire), &written) == MC_V0_ENCODE_OK &&
              written == MC_V0_MAX_FRAME_SIZE &&
              mc_v0_decode_decision(wire, written, &roundtrip) == MC_V0_DECODE_OK &&
              roundtrip.answers[0].selected == 1u && roundtrip.answers[2].selected == 3u,
          "nn_infer_wire_roundtrip_128b");

    /* Custom mc_nn_trunk_fn NPU swap-in hook (without CPU arena needed). */
    uint32_t npu_calls = 0u;
    mock_npu_ctx npu = {{-3.5f, 0.0f}, MC_NN_OK, &npu_calls};
    float npu_features[2] = {0.0f, 0.0f};
    mc_nn_workspace npu_ws = {NULL, 0u, npu_features, 2u};
    mc_v0_answer npu_answers[4];
    memset(npu_answers, 0, sizeof(npu_answers));
    check(mc_nn_infer(&model, mock_npu_trunk, &npu, inputs, 6u, &npu_ws, npu_answers, 4u) ==
                  MC_NN_OK &&
              npu_calls == 1u && npu_answers[0].selected == 0u &&
              npu_answers[0].probabilities[0] > 0.97f,
          "nn_infer_npu_hook_swap");

    /* Negative & atomicity guards: answers buffer must remain byte-for-byte untouched. */
    mc_v0_answer sentinel[4];
    memcpy(sentinel, answers, sizeof(sentinel));

    mc_nn_model_desc bad_abi = model;
    bad_abi.abi_version = 99u;
    check(mc_nn_validate_model(&bad_abi) == MC_V0_ERROR_ARGUMENT &&
              mc_nn_infer(&bad_abi, NULL, NULL, inputs, 6u, &ws, sentinel, 4u) ==
                  MC_V0_ERROR_ARGUMENT &&
              memcmp(sentinel, answers, sizeof(sentinel)) == 0,
          "nn_reject_bad_abi_atomic");

    mc_nn_workspace short_ws = {arena, 8u, features, 2u};
    check(mc_nn_infer(&model, NULL, NULL, inputs, 6u, &short_ws, sentinel, 4u) ==
                  MC_V0_ERROR_LENGTH &&
              memcmp(sentinel, answers, sizeof(sentinel)) == 0,
          "nn_reject_short_arena_atomic");

    float nan_in[6] = {1.0f, NAN, 2.0f, 0.0f, 1.0f, -1.0f};
    check(mc_nn_infer(&model, NULL, NULL, nan_in, 6u, &ws, sentinel, 4u) ==
                  MC_V0_ERROR_DECISION &&
              memcmp(sentinel, answers, sizeof(sentinel)) == 0,
          "nn_reject_nan_input_atomic");

    mock_npu_ctx bad_npu = {{NAN, 0.0f}, MC_NN_OK, NULL};
    check(mc_nn_infer(&model, mock_npu_trunk, &bad_npu, inputs, 6u, &npu_ws, sentinel, 4u) ==
                  MC_V0_ERROR_DECISION &&
              memcmp(sentinel, answers, sizeof(sentinel)) == 0,
          "nn_reject_npu_nan_feature_atomic");

    mock_npu_ctx fail_npu = {{0.0f, 0.0f}, MC_V0_ERROR_DECISION, NULL};
    check(mc_nn_infer(&model, mock_npu_trunk, &fail_npu, inputs, 6u, &npu_ws, sentinel, 4u) ==
                  MC_V0_ERROR_DECISION &&
              memcmp(sentinel, answers, sizeof(sentinel)) == 0,
          "nn_reject_npu_error_atomic");
}

typedef struct {
    uint16_t status;
    float inputs[4];
} hil_test_feat_ctx;

static uint16_t hil_test_feature_cb(const void *feature_ctx,
                                    const mc_v0_state *state,
                                    float *inputs_out, size_t input_count) {
    (void)state;
    const hil_test_feat_ctx *ctx = (const hil_test_feat_ctx *)feature_ctx;
    if (ctx == NULL || input_count != 4u) {
        return MC_V0_STATUS_FAULT;
    }
    if (ctx->status != MC_V0_STATUS_OK) {
        return ctx->status;
    }
    for (size_t i = 0u; i < 4u; ++i) {
        inputs_out[i] = ctx->inputs[i];
    }
    return MC_V0_STATUS_OK;
}

typedef struct {
    uint32_t *now_us;
    uint32_t step_us;
} hil_test_clock_ctx;

static uint32_t hil_test_clock_cb(const void *clock_ctx) {
    const hil_test_clock_ctx *ctx = (const hil_test_clock_ctx *)clock_ctx;
    uint32_t cur = *(ctx->now_us);
    *(ctx->now_us) += ctx->step_us;
    return cur;
}

typedef struct {
    uint8_t last_frame[MC_V0_MAX_FRAME_SIZE];
    size_t last_len;
    uint32_t tx_count;
} hil_test_tx_ctx;

static mc_v0_result hil_test_tx_cb(void *tx_ctx, const uint8_t *frame,
                                   size_t frame_len) {
    hil_test_tx_ctx *ctx = (hil_test_tx_ctx *)tx_ctx;
    if (ctx == NULL || frame == NULL || frame_len > sizeof(ctx->last_frame)) {
        return MC_V0_ERROR_LENGTH;
    }
    memcpy(ctx->last_frame, frame, frame_len);
    ctx->last_len = frame_len;
    ++ctx->tx_count;
    return MC_HIL_OK;
}

static void test_hil_runner(void) {
    /* Minimal 3-question catalogue-1 student (Linear 4->2 ReLU -> 3 heads, 100 B wire). */
    static const int8_t w0[8] = {
        INT8_C(2), INT8_C(0), INT8_C(0), INT8_C(0),
        INT8_C(0), INT8_C(2), INT8_C(0), INT8_C(0),
    };
    static const int32_t b0[2] = {INT32_C(0), INT32_C(0)};
    static const float m0[2] = {1.0f, 1.0f};
    static const float h0_w[2] = {1.0f, 0.0f};
    static const float h0_b[1] = {0.0f};
    static const float h1_w[8] = {0.0f, 0.0f, 1.0f, 0.0f, 0.0f, 0.0f, 0.0f, 0.0f};
    static const float h1_b[4] = {0.0f, 0.0f, 0.0f, 0.0f};
    static const float h2_w[8] = {0.0f, 0.0f, 0.0f, 0.0f, 0.0f, 0.0f, 1.0f, 0.0f};
    static const float h2_b[4] = {0.0f, 0.0f, 0.0f, 0.0f};

    static const mc_nn_layer_desc layers[1] = {
        {
            .op = MC_NN_OP_LINEAR,
            .activation = MC_NN_ACT_RELU,
            .in_c = 4u, .in_h = 1u, .in_w = 1u,
            .out_c = 2u, .out_h = 1u, .out_w = 1u,
            .k_h = 0u, .k_w = 0u, .stride_h = 0u, .stride_w = 0u,
            .pad_h = 0u, .pad_w = 0u, .groups = 0u,
            .in_zero_point = INT8_C(0), .out_zero_point = (int8_t)(-128),
            .in_scale = 0.5f, .out_scale = 0.25f,
            .weights = w0, .weight_count = 8u,
            .biases = b0, .bias_count = 2u,
            .out_multipliers = m0, .multiplier_count = 2u,
        },
    };
    static const mc_nn_head_desc heads[3] = {
        {1u, MC_V0_TYPE_NOUL, 2u, 0u, h0_w, 2u, h0_b, 1u},
        {2u, MC_V0_TYPE_CHOICE, 4u, 0u, h1_w, 8u, h1_b, 4u},
        {3u, MC_V0_TYPE_SCORE, 4u, 0u, h2_w, 8u, h2_b, 4u},
    };
    static const mc_nn_model_desc model = {
        .abi_version = MC_NN_ABI_VERSION,
        .model_version = 1u,
        .catalogue_version = MC_V0_RULES_CATALOGUE_VERSION,
        .input_count = 4u,
        .grid_count = 4u,
        .aux_count = 0u,
        .feature_count = 2u,
        .layer_count = 1u,
        .spatial_layer_count = 0u,
        .head_count = 3u,
        .input_zero_point = INT8_C(0),
        .aux_zero_point = INT8_C(0),
        .feature_zero_point = (int8_t)(-128),
        ._pad = 0u,
        .input_scale = 0.5f,
        .aux_scale = 0.0f,
        .feature_scale = 0.25f,
        .input_mean = NULL,
        .input_inv_std = NULL,
        .layers = layers,
        .heads = heads,
        .required_arena_bytes = 8u,
    };

    int8_t arena[8] = {0};
    float features[2] = {0.0f, 0.0f};
    float in_buf[4] = {0.0f, 0.0f, 0.0f, 0.0f};
    hil_test_feat_ctx feat_ctx = {MC_V0_STATUS_OK, {2.0f, 0.0f, 0.0f, 0.0f}};
    uint32_t clock_us = 1000u;
    hil_test_clock_ctx clk_ctx = {&clock_us, 350u};
    hil_test_tx_ctx tx_ctx;
    memset(&tx_ctx, 0, sizeof(tx_ctx));

    mc_hil_config cfg = {
        .model = &model,
        .trunk_fn = NULL,
        .trunk_ctx = NULL,
        .feature_fn = hil_test_feature_cb,
        .feature_ctx = &feat_ctx,
        .clock_fn = hil_test_clock_cb,
        .clock_ctx = &clk_ctx,
        .tx_fn = hil_test_tx_cb,
        .tx_ctx = &tx_ctx,
        .workspace = {arena, sizeof(arena), features, 2u},
        .input_buf = in_buf,
        .input_cap = 4u,
    };

    mc_hil_runner runner;
    memset(&runner, 0, sizeof(runner));
    check(mc_hil_feed(&runner, k_state_missing_health, 1u) == MC_V0_ERROR_ARGUMENT,
          "hil_reject_uninit_feed");
    check(mc_hil_init(&runner, &cfg) == MC_HIL_OK, "hil_init_ok");

    /* Feed leading garbage + 92-byte State frame in 7-byte UART chunks. */
    uint8_t wire_rx[96];
    wire_rx[0] = 0xAAu;
    wire_rx[1] = 0x55u;
    wire_rx[2] = 0x00u;
    wire_rx[3] = 0xFFu;
    memcpy(wire_rx + 4u, k_state_missing_health, sizeof(k_state_missing_health));
    for (size_t off = 0u; off < sizeof(wire_rx); off += 7u) {
        size_t chunk = (sizeof(wire_rx) - off < 7u) ? (sizeof(wire_rx) - off) : 7u;
        check(mc_hil_feed(&runner, wire_rx + off, chunk) == MC_HIL_OK, "hil_feed_chunk");
    }
    check(tx_ctx.tx_count == 1u && tx_ctx.last_len == 100u && runner.frames_ok == 1u,
          "hil_emits_100b_student_decision");

    mc_v0_decision decoded = {0};
    check(mc_v0_decode_decision(tx_ctx.last_frame, tx_ctx.last_len, &decoded) ==
                  MC_V0_DECODE_OK &&
              decoded.status == MC_V0_STATUS_OK &&
              decoded.catalogue_version == MC_V0_RULES_CATALOGUE_VERSION &&
              decoded.model_version == 1u && decoded.sequence == 42u &&
              decoded.timestamp_us == 50000u && decoded.latency_us == 350u &&
              decoded.answers[0].selected == 1u && decoded.answers[1].selected == 1u &&
              decoded.answers[2].selected == 3u,
          "hil_decode_student_decision_exact");

    /* Echoed Decision frame on RX must be ignored without emitting a reply. */
    check(mc_hil_feed(&runner, tx_ctx.last_frame, tx_ctx.last_len) == MC_HIL_OK &&
              tx_ctx.tx_count == 1u,
          "hil_ignores_echoed_decision");

    /* Feature callback stale reject -> 36-byte REJECT_STALE_INPUT frame. */
    feat_ctx.status = MC_V0_STATUS_REJECT_STALE_INPUT;
    check(mc_hil_feed(&runner, k_state_missing_health, sizeof(k_state_missing_health)) ==
                  MC_HIL_OK &&
              tx_ctx.tx_count == 2u && tx_ctx.last_len == 36u &&
              runner.frames_rejected == 1u,
          "hil_emits_36b_stale_reject");
    check(mc_v0_decode_decision(tx_ctx.last_frame, tx_ctx.last_len, &decoded) ==
                  MC_V0_DECODE_OK &&
              decoded.status == MC_V0_STATUS_REJECT_STALE_INPUT &&
              decoded.model_version == 1u && decoded.answer_mask == 0u,
          "hil_decode_stale_reject");

    /* NaN input from feature callback -> fail-closed 36-byte FAULT frame. */
    feat_ctx.status = MC_V0_STATUS_OK;
    feat_ctx.inputs[0] = NAN;
    check(mc_hil_feed(&runner, k_state_missing_health, sizeof(k_state_missing_health)) ==
                  MC_HIL_OK &&
              tx_ctx.tx_count == 3u && tx_ctx.last_len == 36u &&
              runner.frames_rejected == 2u,
          "hil_emits_36b_fault_on_nan");
    check(mc_v0_decode_decision(tx_ctx.last_frame, tx_ctx.last_len, &decoded) ==
                  MC_V0_DECODE_OK &&
              decoded.status == MC_V0_STATUS_FAULT && decoded.answer_mask == 0u,
          "hil_decode_nan_fault");

    /* NPU swap-in hook through HIL runner without CPU arena. */
    uint32_t npu_calls = 0u;
    mock_npu_ctx npu = {{-3.5f, 0.0f}, MC_NN_OK, &npu_calls};
    feat_ctx.inputs[0] = 1.0f;
    mc_hil_config npu_cfg = cfg;
    npu_cfg.trunk_fn = mock_npu_trunk;
    npu_cfg.trunk_ctx = &npu;
    npu_cfg.workspace.arena = NULL;
    npu_cfg.workspace.arena_bytes = 0u;
    mc_hil_runner npu_runner;
    check(mc_hil_init(&npu_runner, &npu_cfg) == MC_HIL_OK &&
              mc_hil_feed(&npu_runner, k_state_missing_health,
                          sizeof(k_state_missing_health)) == MC_HIL_OK &&
              npu_calls == 1u && tx_ctx.last_len == 100u &&
              mc_v0_decode_decision(tx_ctx.last_frame, tx_ctx.last_len, &decoded) ==
                  MC_V0_DECODE_OK &&
              decoded.answers[0].selected == 0u,
          "hil_npu_hook_swap");
}

int main(void) {
    qemu_puts("[QEMU-M55] Starting Cortex-M55 hard-float reference suite...\n");
    test_codec_and_golden();
    test_codec_negative_and_boundaries();
    test_stream_stress();
    test_history();
    test_math_heads_and_assembly();
    test_rules_engine();
    test_host_action_wire_consumer();
    test_rules_flank_memory();
    test_rules_flank_tracker_and_packer();
    test_nn_trunk_and_infer();
    test_hil_runner();
    if (g_failures == 0) {
        qemu_puts("[QEMU-M55] ALL CHECKS PASSED\n");
        return 0;
    }
    qemu_puts("[QEMU-M55] SUITE FAILED\n");
    return 1;
}
