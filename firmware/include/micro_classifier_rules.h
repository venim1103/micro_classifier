#ifndef MICRO_CLASSIFIER_RULES_H
#define MICRO_CLASSIFIER_RULES_H

#include "micro_classifier_codec.h"
#include "micro_classifier_history.h"

#define MC_V0_RULES_OK MC_V0_DECODE_OK
#define MC_V0_RULES_GRID_SIDE UINT32_C(8)
#define MC_V0_RULES_GRID_CELLS UINT32_C(64)
#define MC_V0_RULES_HISTORY_TICKS MC_V0_STATE_HISTORY_TICKS
#define MC_V0_RULES_MEMORY_CAPACITY UINT32_C(32)
#define MC_V0_RULES_MEMORY_TTL_TICKS UINT32_C(64)
#define MC_V0_FLANK_BINS UINT32_C(8)
#define MC_V0_ROVER_HISTORY_FLANK_INPUTS UINT32_C(269)

typedef struct {
    double dt;
    double radius;
    double max_speed;
    double acceleration;
    double max_turn_rate;
    double field_of_view;
    double max_range;
    double noise_std;
    double tof_mount_height;
    double tof_mount_pitch;
    uint32_t latency_ticks;
    uint32_t odometry_latency_ticks;
    uint32_t history_ticks;
    uint8_t has_tof_mount_height;
} mc_v0_rules_config;

typedef struct {
    double floor_band_m;
    double max_age_s;
    uint8_t has_max_age_s;
    uint8_t register_motion;
} mc_v0_rules_settings;

typedef struct {
    uint32_t tick;
    double time_s;
    uint32_t tof_sample_tick;
    double tof_age_s;
    uint32_t ego_sample_tick;
    double ego_age_s;
    float ego[4];
    float goal_body_m[2];
    float tof_m[MC_V0_RULES_GRID_CELLS];
    uint8_t tof_valid[MC_V0_RULES_GRID_CELLS];
    uint8_t has_tof_sample_tick;
    uint8_t has_history;
    uint32_t history_count;
    float history_ego[MC_V0_RULES_HISTORY_TICKS][4];
    float history_tof_m[MC_V0_RULES_HISTORY_TICKS][MC_V0_RULES_GRID_CELLS];
    uint8_t history_tof_valid[MC_V0_RULES_HISTORY_TICKS][MC_V0_RULES_GRID_CELLS];
    uint8_t history_valid[MC_V0_RULES_HISTORY_TICKS];
} mc_v0_rules_input;

typedef struct {
    double speed_m_s;
    double turn_rate_rad_s;
    uint8_t admitted;
} mc_v0_host_action;

/* Caller-owned, fixed-capacity body-frame flank obstacle memory.
 * Propagates previously seen near-field obstacle points across ticks via
 * odometry integration so obstacles rotated outside the +/-FOV/2 sensor cone
 * remain tracked beyond the 8-tick observation history window.
 */
typedef struct {
    double x[MC_V0_RULES_MEMORY_CAPACITY];
    double y[MC_V0_RULES_MEMORY_CAPACITY];
    uint32_t last_seen_tick[MC_V0_RULES_MEMORY_CAPACITY];
    uint32_t count;
    uint32_t last_tick;
    uint32_t last_ref_tick;
    uint8_t initialized;
} mc_v0_rules_memory;

void mc_v0_rules_config_default(mc_v0_rules_config *config);
void mc_v0_rules_settings_default(mc_v0_rules_settings *settings);
void mc_v0_rules_memory_reset(mc_v0_rules_memory *memory);

/* Unqualified observation-only heuristic for the synthetic rover profile.
 * Populates a catalogue-1 (3-question, model_version 0) mc_v0_decision.
 * Returns MC_V0_RULES_OK when config/settings/pointers are valid (including
 * when output->status is REJECT_STALE_INPUT or REJECT_OUT_OF_DOMAIN).
 */
mc_v0_result mc_v0_rules_decide(const mc_v0_rules_input *input,
                                const mc_v0_rules_config *config,
                                const mc_v0_rules_settings *settings,
                                mc_v0_decision *output);

/* Same heuristic with optional caller-owned flank obstacle memory.
 * Passing memory == NULL is identical to mc_v0_rules_decide().
 * Rejected frames (STALE / OUT_OF_DOMAIN) and invalid arguments do not mutate
 * memory.
 */
mc_v0_result mc_v0_rules_decide_with_memory(const mc_v0_rules_input *input,
                                            const mc_v0_rules_config *config,
                                            const mc_v0_rules_settings *settings,
                                            mc_v0_rules_memory *memory,
                                            mc_v0_decision *output);

/* Diagnostic host wire-safety consumer matching sim/rules.py:host_action().
 * Decodes state_frame and decision_frame via mc_v0_decode_{state,decision}(),
 * enforces wire/catalogue/sequence/timestamp/validity/staleness gates, and
 * commands fail-closed braking (0.0, 0.0, admitted=0) on any absence,
 * corruption, rejection, or sector == NONE.
 * Returns MC_V0_ERROR_ARGUMENT only if config/settings/output is invalid/NULL.
 */
mc_v0_result mc_v0_rules_host_action(const uint8_t *state_frame,
                                     size_t state_length,
                                     const uint8_t *decision_frame,
                                     size_t decision_length,
                                     const mc_v0_rules_config *config,
                                     const mc_v0_rules_settings *settings,
                                     mc_v0_host_action *output);

/* Pure sensor-geometry port of train/rover_demo.py:RoverFlankTracker.update().
 * Advances caller-owned 32-point odometry memory to the current tick, writes
 * 8 bounded [0.0f, 1.0f] polar closeness bins into summary_out[0..7], then
 * ingests current + historical blindspot obstacles into memory.
 * Never invokes heuristic rules decision logic.
 */
mc_v0_result mc_v0_rules_flank_update(const mc_v0_rules_input *input,
                                      const mc_v0_rules_config *config,
                                      const mc_v0_rules_settings *settings,
                                      mc_v0_rules_memory *memory,
                                      float *summary_out);

/* Standalone 269-float feature packer for Demo Task #1 history_flank mode.
 * Writes [cur_norm(64), cur_valid(64), prev_norm(64), delta(64), ego(4),
 * tof_age_norm(1), flank_bins(8)] into inputs_out[0..268] and updates memory.
 * On invalid arguments, short input_cap, or non-finite ego/tof_age_s, returns
 * an error without mutating memory or inputs_out.
 */
mc_v0_result mc_v0_rules_pack_history_flank(const mc_v0_rules_input *input,
                                            const mc_v0_rules_config *config,
                                            const mc_v0_rules_settings *settings,
                                            mc_v0_rules_memory *memory,
                                            float *inputs_out,
                                            size_t input_cap);

#endif
