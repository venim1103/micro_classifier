#ifndef MICRO_CLASSIFIER_RULES_H
#define MICRO_CLASSIFIER_RULES_H

#include "micro_classifier_codec.h"
#include "micro_classifier_history.h"

#define MC_V0_RULES_OK MC_V0_DECODE_OK
#define MC_V0_RULES_GRID_SIDE UINT32_C(8)
#define MC_V0_RULES_GRID_CELLS UINT32_C(64)
#define MC_V0_RULES_HISTORY_TICKS MC_V0_STATE_HISTORY_TICKS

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

void mc_v0_rules_config_default(mc_v0_rules_config *config);
void mc_v0_rules_settings_default(mc_v0_rules_settings *settings);

/* Unqualified observation-only heuristic for the synthetic rover profile.
 * Populates a catalogue-1 (3-question, model_version 0) mc_v0_decision.
 * Returns MC_V0_RULES_OK when config/settings/pointers are valid (including
 * when output->status is REJECT_STALE_INPUT or REJECT_OUT_OF_DOMAIN).
 */
mc_v0_result mc_v0_rules_decide(const mc_v0_rules_input *input,
                                const mc_v0_rules_config *config,
                                const mc_v0_rules_settings *settings,
                                mc_v0_decision *output);

#endif
