#include "micro_classifier_rules.h"

#include <float.h>
#include <math.h>
#include <string.h>

#if defined(__FAST_MATH__) || (defined(__FINITE_MATH_ONLY__) && __FINITE_MATH_ONLY__ > 0)
#error "Rules reference requires finite-value checks; fast math is unsupported"
#endif

_Static_assert(sizeof(float) == 4 && FLT_RADIX == 2 && FLT_MANT_DIG == 24 &&
               FLT_MAX_EXP == 128 && FLT_MIN_EXP == -125,
               "Rules reference requires IEEE-754 binary32 float");
_Static_assert(DBL_MANT_DIG >= 53 && DBL_MAX_EXP >= 1024,
               "Rules reference requires at least binary64 precision and range");
_Static_assert(MC_V0_RULES_GRID_SIDE == 8 && MC_V0_RULES_GRID_CELLS == 64 &&
               MC_V0_RULES_HISTORY_TICKS == 8,
               "Rules reference requires 8x8 ToF grid and 8 history ticks");

static const double k_pi = 3.14159265358979323846;
static const double k_two_pi = 6.28318530717958647692;
static const double k_step_cap = 0.05;
static const double k_memory_max_range_m = 1.6;
static const double k_memory_min_x_m = -0.60;
static const double k_memory_merge_dist_sq = 0.08 * 0.08;

typedef struct {
    double cos_a[MC_V0_RULES_GRID_SIDE];
    double sin_a[MC_V0_RULES_GRID_SIDE];
    double pitch_cos;
    double pitch_sin;
} ray_lut;

typedef struct {
    double reg_x;
    double reg_y;
    double reg_cos;
    double reg_sin;
    double rel_x[MC_V0_RULES_HISTORY_TICKS];
    double rel_y[MC_V0_RULES_HISTORY_TICKS];
    double rel_cos[MC_V0_RULES_HISTORY_TICKS];
    double rel_sin[MC_V0_RULES_HISTORY_TICKS];
    uint64_t current_obs_mask;
    uint64_t blindspot_mask[MC_V0_RULES_HISTORY_TICKS];
    const mc_v0_rules_memory *memory;
    uint8_t capture_slot[MC_V0_RULES_HISTORY_TICKS];
    uint8_t registered_mode;
} obstacle_ctx;

typedef struct {
    double px[33];
    double py[33];
    size_t count;
} polyline_batch;

static int is_close_val(double a, double b, double rel_tol, double abs_tol) {
    if (!isfinite(a) || !isfinite(b)) {
        return 0;
    }
    double max_ab = fmax(fabs(a), fabs(b));
    double tol = fmax(rel_tol * max_ab, abs_tol);
    return fabs(a - b) <= tol;
}

static double clamp_val(double value, double low, double high) {
    if (value < low) {
        return low;
    }
    if (value > high) {
        return high;
    }
    return value;
}

static double wrap_angle(double angle) {
    double wrapped = fmod(angle + k_pi, k_two_pi);
    if (wrapped < 0.0) {
        wrapped += k_two_pi;
    }
    return wrapped - k_pi;
}

static void integrate_pose(double *x, double *y, double *yaw,
                           double speed, double turn_rate, double seconds) {
    double angle = turn_rate * seconds;
    double half_angle = angle * 0.5;
    double midpoint = *yaw + half_angle;
    double sinc_val = (half_angle == 0.0) ? 1.0 : (sin(half_angle) / half_angle);
    double distance = (speed * seconds) * sinc_val;
    *x += distance * cos(midpoint);
    *y += distance * sin(midpoint);
    *yaw = wrap_angle(*yaw + angle);
}

static double stopping_envelope_m(double speed, double age_s,
                                  const mc_v0_rules_config *config) {
    return config->radius + speed * (age_s + config->dt) +
           (speed * speed) / (2.0 * config->acceleration);
}

static void build_ray_lut(const mc_v0_rules_config *config, ray_lut *lut) {
    double half_fov = config->field_of_view * 0.5;
    double step = -config->field_of_view / 7.0;
    for (size_t k = 0; k < MC_V0_RULES_GRID_SIDE; ++k) {
        double angle = (k == 7u) ? (-half_fov) : (half_fov + (double)k * step);
        lut->cos_a[k] = cos(angle);
        lut->sin_a[k] = sin(angle);
    }
    lut->pitch_cos = cos(config->tof_mount_pitch);
    lut->pitch_sin = sin(config->tof_mount_pitch);
}

static void ray_direction(const ray_lut *lut, size_t row, size_t col,
                          double *rx, double *ry, double *rz) {
    double fwd = lut->cos_a[row] * lut->cos_a[col];
    double left = lut->cos_a[row] * lut->sin_a[col];
    double up = lut->sin_a[row];
    *rx = lut->pitch_cos * fwd + lut->pitch_sin * up;
    *ry = left;
    *rz = -lut->pitch_sin * fwd + lut->pitch_cos * up;
}

static int valid_config(const mc_v0_rules_config *c) {
    if (c == NULL) {
        return 0;
    }
    if (!isfinite(c->dt) || c->dt <= 0.0 ||
        !isfinite(c->radius) || c->radius <= 0.0 ||
        !isfinite(c->max_speed) || c->max_speed <= 0.0 ||
        !isfinite(c->acceleration) || c->acceleration <= 0.0 ||
        !isfinite(c->max_turn_rate) || c->max_turn_rate <= 0.0 ||
        !isfinite(c->field_of_view) || c->field_of_view <= 0.0 ||
        c->field_of_view >= k_pi ||
        !isfinite(c->max_range) || c->max_range <= 0.0 ||
        !isfinite(c->noise_std) || c->noise_std < 0.0 ||
        !isfinite(c->tof_mount_pitch) || fabs(c->tof_mount_pitch) >= (k_pi * 0.5) ||
        c->history_ticks == 0u || c->history_ticks > MC_V0_RULES_HISTORY_TICKS ||
        c->has_tof_mount_height > 1u) {
        return 0;
    }
    if (c->has_tof_mount_height &&
        (!isfinite(c->tof_mount_height) || c->tof_mount_height <= 0.0)) {
        return 0;
    }
    return 1;
}

static int valid_settings(const mc_v0_rules_settings *s) {
    if (s == NULL) {
        return 0;
    }
    if (s->register_motion > 1u || s->has_max_age_s > 1u ||
        !isfinite(s->floor_band_m) || s->floor_band_m < 0.0) {
        return 0;
    }
    if (s->has_max_age_s && (!isfinite(s->max_age_s) || s->max_age_s < 0.0)) {
        return 0;
    }
    return 1;
}

static int validate_input_and_state(const mc_v0_rules_input *input,
                                    const mc_v0_rules_config *config,
                                    uint32_t *seq_out,
                                    uint32_t *ts_us_out,
                                    uint32_t *ego_age_us_out) {
    if (input->has_tof_sample_tick > 1u || input->has_history > 1u) {
        return 0;
    }
    for (size_t k = 0; k < 4u; ++k) {
        if (!isfinite(input->ego[k])) {
            return 0;
        }
    }
    if (!isfinite(input->goal_body_m[0]) || !isfinite(input->goal_body_m[1])) {
        return 0;
    }
    double speed_lim = fmax(config->max_speed, (double)(float)config->max_speed);
    double turn_lim = fmax(config->max_turn_rate, (double)(float)config->max_turn_rate);
    double range_lim = fmax(config->max_range, (double)(float)config->max_range);
    if ((double)input->ego[0] < 0.0 || (double)input->ego[0] > speed_lim ||
        fabs((double)input->ego[1]) > turn_lim) {
        return 0;
    }
    int any_valid = 0;
    for (size_t cell = 0; cell < MC_V0_RULES_GRID_CELLS; ++cell) {
        if (input->tof_valid[cell] > 1u) {
            return 0;
        }
        float rng = input->tof_m[cell];
        if (!isfinite(rng) || (double)rng < 0.0 || (double)rng > range_lim) {
            return 0;
        }
        if (!input->tof_valid[cell]) {
            if (rng != 0.0f) {
                return 0;
            }
        } else {
            any_valid = 1;
        }
    }
    if (!input->has_tof_sample_tick) {
        if (any_valid) {
            return 0;
        }
    } else if (input->tof_sample_tick > input->tick) {
        return 0;
    }
    if (!isfinite(input->tof_age_s) || input->tof_age_s < 0.0) {
        return 0;
    }
    double clamped_speed = fmin((double)input->ego[0], config->max_speed);
    double env = stopping_envelope_m(clamped_speed, input->tof_age_s, config);
    if (!isfinite(env)) {
        return 0;
    }
    if (input->has_tof_sample_tick) {
        double expected_tof_age = (double)(input->tick - input->tof_sample_tick) * config->dt;
        if (!is_close_val(input->tof_age_s, expected_tof_age, 1e-6, 1e-9)) {
            return 0;
        }
    }

    /* state_from_observation + encode_state domain checks */
    if (!isfinite(input->time_s) || input->time_s < 0.0 ||
        !isfinite(input->ego_age_s) || input->ego_age_s < 0.0 ||
        input->ego_sample_tick > input->tick) {
        return 0;
    }
    double expected_ego_age =
        (input->tick > 0u)
            ? (((double)(input->tick - input->ego_sample_tick) / (double)input->tick) *
               input->time_s)
            : 0.0;
    if (!is_close_val(input->ego_age_s, expected_ego_age, 1e-6, 1e-9)) {
        return 0;
    }
    if (input->ego_age_s >= (double)MC_V0_UNKNOWN_AGE_US / 1000000.0) {
        return 0;
    }
    double age_us_d = rint(input->ego_age_s * 1000000.0);
    if (!isfinite(age_us_d) || age_us_d < 0.0 || age_us_d >= (double)MC_V0_UNKNOWN_AGE_US) {
        return 0;
    }
    double ts_d = rint(input->time_s * 1000000.0);
    if (!isfinite(ts_d) || ts_d < 0.0) {
        return 0;
    }
    double ts_mod = fmod(ts_d, 4294967296.0);
    if (ts_mod < 0.0) {
        ts_mod += 4294967296.0;
    }
    *seq_out = input->tick;
    *ts_us_out = (uint32_t)ts_mod;
    *ego_age_us_out = (uint32_t)age_us_d;
    return 1;
}

static int compute_registered_motion(const mc_v0_rules_input *input,
                                     const mc_v0_rules_config *config,
                                     double *pos_x, double *pos_y, double *yaw) {
    uint32_t n = config->history_ticks;
    uint32_t age_ticks = input->tick - input->tof_sample_tick;
    if (config->odometry_latency_ticks != 0u ||
        input->ego_sample_tick != input->tick ||
        !input->has_history ||
        input->history_count != n ||
        age_ticks >= n ||
        !is_close_val(input->time_s, (double)input->tick * config->dt, 1e-6, 1e-9)) {
        return 0;
    }
    for (uint32_t slot = 0; slot < n; ++slot) {
        if (input->history_valid[slot] > 1u) {
            return 0;
        }
        for (size_t k = 0; k < 4u; ++k) {
            if (!isfinite(input->history_ego[slot][k])) {
                return 0;
            }
        }
    }
    for (uint32_t slot = n - 1u - age_ticks; slot < n; ++slot) {
        if (!input->history_valid[slot]) {
            return 0;
        }
    }
    for (size_t k = 0; k < 4u; ++k) {
        if (input->history_ego[n - 1u][k] != input->ego[k]) {
            return 0;
        }
    }
    double speed_lim = fmax(config->max_speed, (double)(float)config->max_speed);
    double turn_lim = fmax(config->max_turn_rate, (double)(float)config->max_turn_rate);
    for (uint32_t slot = n - age_ticks; slot < n; ++slot) {
        double v = (double)input->history_ego[slot][0];
        double w = (double)input->history_ego[slot][1];
        if (v < 0.0 || v > speed_lim || fabs(w) > turn_lim) {
            return 0;
        }
    }
    double x = 0.0;
    double y = 0.0;
    double heading = 0.0;
    for (uint32_t slot = n - age_ticks; slot < n; ++slot) {
        integrate_pose(&x, &y, &heading,
                       (double)input->history_ego[slot][0],
                       (double)input->history_ego[slot][1],
                       config->dt);
    }
    *pos_x = x;
    *pos_y = y;
    *yaw = heading;
    return 1;
}

static double ray_floor_band(double ray_z,
                             const mc_v0_rules_config *config,
                             const mc_v0_rules_settings *settings) {
    double noise_band = fmin(0.9 * config->tof_mount_height,
                             4.5 * config->noise_std * fabs(ray_z));
    return fmax(settings->floor_band_m, noise_band);
}

static void init_blindspot_history(const mc_v0_rules_input *input,
                                   const mc_v0_rules_config *config,
                                   const mc_v0_rules_settings *settings,
                                   const ray_lut *lut,
                                   obstacle_ctx *ctx) {
    uint32_t n = config->history_ticks;
    if (!input->has_history || input->history_count != n ||
        input->ego_sample_tick > input->tick) {
        return;
    }
    uint32_t ego_lag_ticks = input->tick - input->ego_sample_tick;
    for (uint32_t slot = 0; slot < n; ++slot) {
        if (input->history_valid[slot] > 1u) {
            return;
        }
        for (size_t k = 0; k < 4u; ++k) {
            if (!isfinite(input->history_ego[slot][k])) {
                return;
            }
        }
        for (size_t cell = 0; cell < MC_V0_RULES_GRID_CELLS; ++cell) {
            if (input->history_tof_valid[slot][cell] > 1u ||
                !isfinite(input->history_tof_m[slot][cell])) {
                return;
            }
        }
    }
    if (!input->history_valid[n - 1u]) {
        return;
    }
    for (size_t k = 0; k < 4u; ++k) {
        if (input->history_ego[n - 1u][k] != input->ego[k]) {
            return;
        }
    }
    for (size_t cell = 0; cell < MC_V0_RULES_GRID_CELLS; ++cell) {
        if (input->history_tof_m[n - 1u][cell] != input->tof_m[cell] ||
            input->history_tof_valid[n - 1u][cell] != input->tof_valid[cell]) {
            return;
        }
    }
    double speed_lim = fmax(config->max_speed, (double)(float)config->max_speed);
    double turn_lim = fmax(config->max_turn_rate, (double)(float)config->max_turn_rate);
    uint32_t first_valid = n;
    for (uint32_t slot = 0; slot < n; ++slot) {
        if (input->history_valid[slot]) {
            if (first_valid == n) {
                first_valid = slot;
            }
            double v = (double)input->history_ego[slot][0];
            double w = (double)input->history_ego[slot][1];
            if (v < 0.0 || v > speed_lim || fabs(w) > turn_lim) {
                return;
            }
        } else if (first_valid != n) {
            /* Non-contiguous valid mask */
            return;
        }
    }
    if (first_valid == n) {
        return;
    }

    uint32_t age_ticks = input->tick - input->tof_sample_tick;
    uint32_t ref_slot = 0u;
    if (settings->register_motion) {
        ref_slot = n - 1u;
    } else {
        if (age_ticks >= n - 1u) {
            return;
        }
        ref_slot = (n - 1u) - age_ticks;
    }
    if (ref_slot <= first_valid) {
        return;
    }

    for (uint32_t start = first_valid; start <= ref_slot; ++start) {
        double x = 0.0;
        double y = 0.0;
        double yaw = 0.0;
        for (uint32_t s = start + 1u; s <= ref_slot; ++s) {
            uint32_t ego_slot =
                (ego_lag_ticks >= (n - 1u) - s) ? (n - 1u) : (s + ego_lag_ticks);
            integrate_pose(&x, &y, &yaw,
                           (double)input->history_ego[ego_slot][0],
                           (double)input->history_ego[ego_slot][1],
                           config->dt);
        }
        ctx->rel_x[start] = x;
        ctx->rel_y[start] = y;
        ctx->rel_cos[start] = cos(yaw);
        ctx->rel_sin[start] = sin(yaw);
    }

    double half_view = config->field_of_view * 0.5;
    for (uint32_t slot = first_valid; slot + 1u < n; ++slot) {
        if (slot > first_valid) {
            int same = 1;
            for (size_t cell = 0; cell < MC_V0_RULES_GRID_CELLS; ++cell) {
                if (input->history_tof_m[slot][cell] != input->history_tof_m[slot - 1u][cell] ||
                    input->history_tof_valid[slot][cell] !=
                        input->history_tof_valid[slot - 1u][cell]) {
                    same = 0;
                    break;
                }
            }
            if (same) {
                continue;
            }
        }
        uint32_t cap = (slot > config->latency_ticks) ? (slot - config->latency_ticks) : 0u;
        if (cap < first_valid) {
            cap = first_valid;
        }
        if (cap >= ref_slot) {
            continue;
        }
        ctx->capture_slot[slot] = (uint8_t)cap;
        double rx0 = ctx->rel_x[cap];
        double ry0 = ctx->rel_y[cap];
        double rc = ctx->rel_cos[cap];
        double rs = ctx->rel_sin[cap];
        uint64_t mask = 0u;
        for (size_t row = 0; row < MC_V0_RULES_GRID_SIDE; ++row) {
            for (size_t col = 0; col < MC_V0_RULES_GRID_SIDE; ++col) {
                size_t cell = row * MC_V0_RULES_GRID_SIDE + col;
                if (!input->history_tof_valid[slot][cell]) {
                    continue;
                }
                double rng = (double)input->history_tof_m[slot][cell];
                if (rng <= 0.0 || rng >= config->max_range) {
                    continue;
                }
                double drx = 0.0;
                double dry = 0.0;
                double drz = 0.0;
                ray_direction(lut, row, col, &drx, &dry, &drz);
                double height = config->tof_mount_height + rng * drz;
                if (height <= ray_floor_band(drz, config, settings)) {
                    continue;
                }
                double dx = rng * drx - rx0;
                double dy = rng * dry - ry0;
                double in_x = dx * rc + dy * rs;
                double in_y = -dx * rs + dy * rc;
                double bearing = atan2(in_y, in_x);
                double dist = hypot(in_x, in_y);
                if (fabs(bearing) > half_view - 1e-6 && dist < config->max_range) {
                    mask |= (UINT64_C(1) << cell);
                }
            }
        }
        ctx->blindspot_mask[slot] = mask;
    }
}

static int point_clears_batch(double ox, double oy, const polyline_batch *batch,
                              double radius_sq) {
    if (batch->count <= 1u) {
        double dx = ox - batch->px[0];
        double dy = oy - batch->py[0];
        return (dx * dx + dy * dy) > radius_sq;
    }
    for (size_t k = 0; k + 1u < batch->count; ++k) {
        double sx = batch->px[k];
        double sy = batch->py[k];
        double vx = batch->px[k + 1u] - sx;
        double vy = batch->py[k + 1u] - sy;
        double len_sq = vx * vx + vy * vy;
        double proj = 0.0;
        if (len_sq > 0.0) {
            double apx = ox - sx;
            double apy = oy - sy;
            proj = clamp_val((apx * vx + apy * vy) / len_sq, 0.0, 1.0);
        }
        double cx = sx + proj * vx;
        double cy = sy + proj * vy;
        double dx = ox - cx;
        double dy = oy - cy;
        if ((dx * dx + dy * dy) <= radius_sq) {
            return 0;
        }
    }
    return 1;
}

static int batch_clears_all_obstacles(const mc_v0_rules_input *input,
                                      const mc_v0_rules_config *config,
                                      const ray_lut *lut,
                                      const obstacle_ctx *ctx,
                                      const polyline_batch *batch,
                                      double radius_sq) {
    uint64_t mask = ctx->current_obs_mask;
    while (mask != 0u) {
        size_t cell = 0u;
        uint64_t tmp = mask;
        while ((tmp & UINT64_C(1)) == 0u) {
            tmp >>= 1u;
            ++cell;
        }
        mask &= ~(UINT64_C(1) << cell);
        size_t row = cell / MC_V0_RULES_GRID_SIDE;
        size_t col = cell % MC_V0_RULES_GRID_SIDE;
        double drx = 0.0;
        double dry = 0.0;
        double drz = 0.0;
        ray_direction(lut, row, col, &drx, &dry, &drz);
        double rng = (double)input->tof_m[cell];
        double ox = rng * drx;
        double oy = rng * dry;
        if (ctx->registered_mode) {
            double dx = ox - ctx->reg_x;
            double dy = oy - ctx->reg_y;
            ox = dx * ctx->reg_cos + dy * ctx->reg_sin;
            oy = -dx * ctx->reg_sin + dy * ctx->reg_cos;
        }
        if (!point_clears_batch(ox, oy, batch, radius_sq)) {
            return 0;
        }
    }

    uint32_t n = config->history_ticks;
    for (uint32_t slot = 0; slot + 1u < n; ++slot) {
        uint64_t hmask = ctx->blindspot_mask[slot];
        if (hmask == 0u) {
            continue;
        }
        uint8_t cap = ctx->capture_slot[slot];
        double rx0 = ctx->rel_x[cap];
        double ry0 = ctx->rel_y[cap];
        double rc = ctx->rel_cos[cap];
        double rs = ctx->rel_sin[cap];
        while (hmask != 0u) {
            size_t cell = 0u;
            uint64_t tmp = hmask;
            while ((tmp & UINT64_C(1)) == 0u) {
                tmp >>= 1u;
                ++cell;
            }
            hmask &= ~(UINT64_C(1) << cell);
            size_t row = cell / MC_V0_RULES_GRID_SIDE;
            size_t col = cell % MC_V0_RULES_GRID_SIDE;
            double drx = 0.0;
            double dry = 0.0;
            double drz = 0.0;
            ray_direction(lut, row, col, &drx, &dry, &drz);
            double rng = (double)input->history_tof_m[slot][cell];
            double dx = rng * drx - rx0;
            double dy = rng * dry - ry0;
            double ox = dx * rc + dy * rs;
            double oy = -dx * rs + dy * rc;
            if (!point_clears_batch(ox, oy, batch, radius_sq)) {
                return 0;
            }
        }
    }

    if (ctx->memory != NULL) {
        uint32_t mcount = ctx->memory->count;
        if (mcount > MC_V0_RULES_MEMORY_CAPACITY) {
            mcount = MC_V0_RULES_MEMORY_CAPACITY;
        }
        for (uint32_t i = 0u; i < mcount; ++i) {
            if (!point_clears_batch(ctx->memory->x[i], ctx->memory->y[i], batch, radius_sq)) {
                return 0;
            }
        }
    }
    return 1;
}

static int push_point_and_check(polyline_batch *batch, double nx, double ny,
                                const mc_v0_rules_input *input,
                                const mc_v0_rules_config *config,
                                const ray_lut *lut,
                                const obstacle_ctx *ctx,
                                double radius_sq) {
    batch->px[batch->count] = nx;
    batch->py[batch->count] = ny;
    ++batch->count;
    if (batch->count == 33u) {
        if (!batch_clears_all_obstacles(input, config, lut, ctx, batch, radius_sq)) {
            return 0;
        }
        batch->px[0] = nx;
        batch->py[0] = ny;
        batch->count = 1u;
    }
    return 1;
}

static size_t step_count_for(double duration) {
    double raw = ceil(duration / k_step_cap);
    if (!isfinite(raw) || raw < 1.0) {
        return 1u;
    }
    return (size_t)raw;
}

static int sweep_polyline_clear(const mc_v0_rules_input *input,
                                const mc_v0_rules_config *config,
                                const ray_lut *lut,
                                const obstacle_ctx *ctx,
                                double speed,
                                double current_turn,
                                double braking_turn,
                                double reaction_s,
                                double lookahead_m,
                                double lookahead_turn_s,
                                double clearance_radius) {
    double radius_sq = clearance_radius * clearance_radius;
    polyline_batch batch;
    batch.px[0] = 0.0;
    batch.py[0] = 0.0;
    batch.count = 1u;

    double x = 0.0;
    double y = 0.0;
    double yaw = 0.0;
    double v = speed;
    int emitted = 0;

    if (reaction_s > 0.0 && v > 0.0) {
        size_t steps = step_count_for(reaction_s);
        double dt = reaction_s / (double)steps;
        for (size_t s = 0; s < steps; ++s) {
            integrate_pose(&x, &y, &yaw, v, current_turn, dt);
            emitted = 1;
            if (!push_point_and_check(&batch, x, y, input, config, lut, ctx, radius_sq)) {
                return 0;
            }
        }
    } else if (reaction_s > 0.0 && current_turn != 0.0) {
        yaw = wrap_angle(yaw + current_turn * reaction_s);
    }

    if (lookahead_m <= 0.0) {
        double braking_s = v / config->acceleration;
        if (braking_s > 0.0) {
            size_t steps = step_count_for(braking_s);
            double dt = braking_s / (double)steps;
            for (size_t s = 0; s < steps; ++s) {
                double v_mid = fmax(0.0, v - 0.5 * config->acceleration * dt);
                integrate_pose(&x, &y, &yaw, v_mid, braking_turn, dt);
                v = fmax(0.0, v - config->acceleration * dt);
                emitted = 1;
                if (!push_point_and_check(&batch, x, y, input, config, lut, ctx, radius_sq)) {
                    return 0;
                }
            }
        }
    } else {
        double probe_speed = fmax(v, config->max_speed * 2.0 / 3.0);
        double remaining = fmax(0.0, lookahead_m - v * reaction_s);
        if (braking_turn != 0.0 && remaining > 0.0) {
            double turn_time = fmin(lookahead_turn_s, remaining / probe_speed);
            size_t steps = step_count_for(turn_time);
            double dt = turn_time / (double)steps;
            for (size_t s = 0; s < steps; ++s) {
                integrate_pose(&x, &y, &yaw, probe_speed, braking_turn, dt);
                emitted = 1;
                if (!push_point_and_check(&batch, x, y, input, config, lut, ctx, radius_sq)) {
                    return 0;
                }
            }
            remaining = fmax(0.0, remaining - probe_speed * turn_time);
        }
        if (remaining > 0.0) {
            double straight_time = remaining / probe_speed;
            size_t steps = step_count_for(straight_time);
            double dt = straight_time / (double)steps;
            for (size_t s = 0; s < steps; ++s) {
                integrate_pose(&x, &y, &yaw, probe_speed, 0.0, dt);
                emitted = 1;
                if (!push_point_and_check(&batch, x, y, input, config, lut, ctx, radius_sq)) {
                    return 0;
                }
            }
        }
    }

    if (batch.count > 1u || !emitted) {
        if (!batch_clears_all_obstacles(input, config, lut, ctx, &batch, radius_sq)) {
            return 0;
        }
    }
    return 1;
}

static void init_rejected_decision(mc_v0_decision *out, uint32_t seq, uint32_t ts_us,
                                   uint16_t status) {
    memset(out, 0, sizeof(*out));
    out->sequence = seq;
    out->timestamp_us = ts_us;
    out->latency_us = 0u;
    out->status = status;
    out->model_version = MC_V0_RULES_MODEL_VERSION;
    out->catalogue_version = MC_V0_RULES_CATALOGUE_VERSION;
    out->answer_mask = 0u;
}

void mc_v0_rules_config_default(mc_v0_rules_config *config) {
    if (config == NULL) {
        return;
    }
    memset(config, 0, sizeof(*config));
    config->dt = 0.05;
    config->radius = 0.18;
    config->max_speed = 0.6;
    config->acceleration = 1.0;
    config->max_turn_rate = 1.5;
    config->field_of_view = k_pi / 4.0;
    config->max_range = 4.0;
    config->noise_std = 0.02;
    config->tof_mount_height = 0.15;
    config->tof_mount_pitch = 0.0;
    config->latency_ticks = 2u;
    config->odometry_latency_ticks = 0u;
    config->history_ticks = MC_V0_RULES_HISTORY_TICKS;
    config->has_tof_mount_height = 1u;
}

void mc_v0_rules_settings_default(mc_v0_rules_settings *settings) {
    if (settings == NULL) {
        return;
    }
    memset(settings, 0, sizeof(*settings));
    settings->floor_band_m = 0.03;
    settings->max_age_s = 0.0;
    settings->has_max_age_s = 0u;
    settings->register_motion = 0u;
}

void mc_v0_rules_memory_reset(mc_v0_rules_memory *memory) {
    if (memory == NULL) {
        return;
    }
    memset(memory, 0, sizeof(*memory));
}

static int history_ego_valid_for_memory(const mc_v0_rules_input *input,
                                        const mc_v0_rules_config *config,
                                        uint32_t start_slot) {
    uint32_t n = config->history_ticks;
    if (!input->has_history || input->history_count != n || start_slot >= n) {
        return 0;
    }
    for (uint32_t slot = 0u; slot < n; ++slot) {
        if (input->history_valid[slot] > 1u) {
            return 0;
        }
        for (size_t k = 0u; k < 4u; ++k) {
            if (!isfinite(input->history_ego[slot][k])) {
                return 0;
            }
        }
    }
    if (!input->history_valid[n - 1u]) {
        return 0;
    }
    for (size_t k = 0u; k < 4u; ++k) {
        if (input->history_ego[n - 1u][k] != input->ego[k]) {
            return 0;
        }
    }
    double speed_lim = fmax(config->max_speed, (double)(float)config->max_speed);
    double turn_lim = fmax(config->max_turn_rate, (double)(float)config->max_turn_rate);
    for (uint32_t slot = start_slot; slot < n; ++slot) {
        if (!input->history_valid[slot]) {
            return 0;
        }
        double v = (double)input->history_ego[slot][0];
        double w = (double)input->history_ego[slot][1];
        if (v < 0.0 || v > speed_lim || fabs(w) > turn_lim) {
            return 0;
        }
    }
    return 1;
}

static void memory_prepare(mc_v0_rules_memory *memory,
                           const mc_v0_rules_input *input,
                           const mc_v0_rules_config *config,
                           uint32_t ref_tick) {
    if (memory == NULL) {
        return;
    }
    if (!memory->initialized || memory->count > MC_V0_RULES_MEMORY_CAPACITY ||
        input->tick <= memory->last_tick || ref_tick < memory->last_ref_tick) {
        mc_v0_rules_memory_reset(memory);
        return;
    }

    uint32_t delta_ref = ref_tick - memory->last_ref_tick;
    double px = 0.0;
    double py = 0.0;
    double pyaw = 0.0;
    if (delta_ref > 0u) {
        uint32_t n = config->history_ticks;
        uint32_t oldest_step = memory->last_ref_tick + 1u;
        uint32_t ego_lag_ticks = input->tick - input->ego_sample_tick;
        if (input->has_history && input->history_count == n) {
            if (input->tick < oldest_step) {
                mc_v0_rules_memory_reset(memory);
                return;
            }
            uint32_t offset = input->tick - oldest_step;
            if (offset >= n) {
                mc_v0_rules_memory_reset(memory);
                return;
            }
            uint32_t start_slot = (n - 1u) - offset;
            if (!history_ego_valid_for_memory(input, config, start_slot)) {
                mc_v0_rules_memory_reset(memory);
                return;
            }
            for (uint32_t step_tick = oldest_step; step_tick <= ref_tick; ++step_tick) {
                uint32_t slot = (n - 1u) - (input->tick - step_tick);
                uint32_t ego_slot =
                    (ego_lag_ticks >= (n - 1u) - slot) ? (n - 1u) : (slot + ego_lag_ticks);
                integrate_pose(&px, &py, &pyaw,
                               (double)input->history_ego[ego_slot][0],
                               (double)input->history_ego[ego_slot][1],
                               config->dt);
            }
        } else if (!input->has_history && input->tick == memory->last_tick + 1u &&
                   delta_ref == 1u) {
            integrate_pose(&px, &py, &pyaw,
                           (double)input->ego[0],
                           (double)input->ego[1],
                           config->dt);
        } else {
            mc_v0_rules_memory_reset(memory);
            return;
        }
    }

    double rc = cos(pyaw);
    double rs = sin(pyaw);
    double max_mem_range = fmin(config->max_range, k_memory_max_range_m);
    double half_view = config->field_of_view * 0.5;
    uint32_t out = 0u;
    for (uint32_t i = 0u; i < memory->count; ++i) {
        double ox = memory->x[i];
        double oy = memory->y[i];
        uint32_t seen = memory->last_seen_tick[i];
        if (!isfinite(ox) || !isfinite(oy) || ref_tick < seen ||
            (ref_tick - seen) > MC_V0_RULES_MEMORY_TTL_TICKS) {
            continue;
        }
        double nx = ox;
        double ny = oy;
        if (delta_ref > 0u) {
            double dx = ox - px;
            double dy = oy - py;
            nx = dx * rc + dy * rs;
            ny = -dx * rs + dy * rc;
        }
        double dist = hypot(nx, ny);
        double brg = atan2(ny, nx);
        if (!isfinite(dist) || !isfinite(brg) || dist >= max_mem_range ||
            nx < k_memory_min_x_m || fabs(brg) <= half_view - 1e-6) {
            continue;
        }
        memory->x[out] = nx;
        memory->y[out] = ny;
        memory->last_seen_tick[out] = seen;
        ++out;
    }
    memory->count = out;
}

static void memory_insert(mc_v0_rules_memory *memory, double nx, double ny, uint32_t seen_tick) {
    uint32_t best = MC_V0_RULES_MEMORY_CAPACITY;
    double best_sq = k_memory_merge_dist_sq;
    for (uint32_t i = 0u; i < memory->count; ++i) {
        double dx = memory->x[i] - nx;
        double dy = memory->y[i] - ny;
        double dsq = dx * dx + dy * dy;
        if (dsq <= best_sq && (best == MC_V0_RULES_MEMORY_CAPACITY || dsq < best_sq)) {
            best = i;
            best_sq = dsq;
        }
    }
    if (best < memory->count) {
        if (seen_tick >= memory->last_seen_tick[best]) {
            memory->x[best] = nx;
            memory->y[best] = ny;
            memory->last_seen_tick[best] = seen_tick;
        }
        return;
    }
    if (memory->count < MC_V0_RULES_MEMORY_CAPACITY) {
        uint32_t idx = memory->count;
        memory->x[idx] = nx;
        memory->y[idx] = ny;
        memory->last_seen_tick[idx] = seen_tick;
        memory->count = idx + 1u;
        return;
    }
    uint32_t victim = 0u;
    uint32_t oldest_seen = memory->last_seen_tick[0];
    double farthest_sq = memory->x[0] * memory->x[0] + memory->y[0] * memory->y[0];
    for (uint32_t i = 1u; i < MC_V0_RULES_MEMORY_CAPACITY; ++i) {
        uint32_t s = memory->last_seen_tick[i];
        double rsq = memory->x[i] * memory->x[i] + memory->y[i] * memory->y[i];
        if (s < oldest_seen || (s == oldest_seen && rsq > farthest_sq)) {
            victim = i;
            oldest_seen = s;
            farthest_sq = rsq;
        }
    }
    if (seen_tick >= oldest_seen) {
        memory->x[victim] = nx;
        memory->y[victim] = ny;
        memory->last_seen_tick[victim] = seen_tick;
    }
}

static void memory_ingest(mc_v0_rules_memory *memory,
                          const mc_v0_rules_input *input,
                          const mc_v0_rules_config *config,
                          uint32_t ref_tick,
                          const ray_lut *lut,
                          const obstacle_ctx *ctx) {
    if (memory == NULL) {
        return;
    }
    double max_mem_range = fmin(config->max_range, k_memory_max_range_m);

    uint64_t mask = ctx->current_obs_mask;
    while (mask != 0u) {
        size_t cell = 0u;
        uint64_t tmp = mask;
        while ((tmp & UINT64_C(1)) == 0u) {
            tmp >>= 1u;
            ++cell;
        }
        mask &= ~(UINT64_C(1) << cell);
        size_t row = cell / MC_V0_RULES_GRID_SIDE;
        size_t col = cell % MC_V0_RULES_GRID_SIDE;
        double drx = 0.0;
        double dry = 0.0;
        double drz = 0.0;
        ray_direction(lut, row, col, &drx, &dry, &drz);
        double rng = (double)input->tof_m[cell];
        double ox = rng * drx;
        double oy = rng * dry;
        if (ctx->registered_mode) {
            double dx = ox - ctx->reg_x;
            double dy = oy - ctx->reg_y;
            ox = dx * ctx->reg_cos + dy * ctx->reg_sin;
            oy = -dx * ctx->reg_sin + dy * ctx->reg_cos;
        }
        if (ox >= k_memory_min_x_m && hypot(ox, oy) < max_mem_range) {
            memory_insert(memory, ox, oy, ref_tick);
        }
    }

    uint32_t n = config->history_ticks;
    for (uint32_t slot = 0u; slot + 1u < n; ++slot) {
        uint64_t hmask = ctx->blindspot_mask[slot];
        if (hmask == 0u) {
            continue;
        }
        uint8_t cap = ctx->capture_slot[slot];
        uint32_t cap_back = (n - 1u) - (uint32_t)cap;
        uint32_t cap_tick = (input->tick >= cap_back) ? (input->tick - cap_back) : 0u;
        double rx0 = ctx->rel_x[cap];
        double ry0 = ctx->rel_y[cap];
        double rc = ctx->rel_cos[cap];
        double rs = ctx->rel_sin[cap];
        while (hmask != 0u) {
            size_t cell = 0u;
            uint64_t tmp = hmask;
            while ((tmp & UINT64_C(1)) == 0u) {
                tmp >>= 1u;
                ++cell;
            }
            hmask &= ~(UINT64_C(1) << cell);
            size_t row = cell / MC_V0_RULES_GRID_SIDE;
            size_t col = cell % MC_V0_RULES_GRID_SIDE;
            double drx = 0.0;
            double dry = 0.0;
            double drz = 0.0;
            ray_direction(lut, row, col, &drx, &dry, &drz);
            double rng = (double)input->history_tof_m[slot][cell];
            double dx = rng * drx - rx0;
            double dy = rng * dry - ry0;
            double ox = dx * rc + dy * rs;
            double oy = -dx * rs + dy * rc;
            if (ox >= k_memory_min_x_m && hypot(ox, oy) < max_mem_range) {
                memory_insert(memory, ox, oy, cap_tick);
            }
        }
    }

    memory->last_tick = input->tick;
    memory->last_ref_tick = ref_tick;
    memory->initialized = 1u;
}

mc_v0_result mc_v0_rules_decide(const mc_v0_rules_input *input,
                                const mc_v0_rules_config *config,
                                const mc_v0_rules_settings *settings,
                                mc_v0_decision *output) {
    return mc_v0_rules_decide_with_memory(input, config, settings, NULL, output);
}

mc_v0_result mc_v0_rules_decide_with_memory(const mc_v0_rules_input *input,
                                            const mc_v0_rules_config *config,
                                            const mc_v0_rules_settings *settings,
                                            mc_v0_rules_memory *memory,
                                            mc_v0_decision *output) {
    if (input == NULL || output == NULL || !valid_config(config) ||
        !valid_settings(settings)) {
        return MC_V0_ERROR_ARGUMENT;
    }

    uint32_t seq = 0u;
    uint32_t ts_us = 0u;
    uint32_t ego_age_us = 0u;
    if (!validate_input_and_state(input, config, &seq, &ts_us, &ego_age_us)) {
        init_rejected_decision(output, 0u, 0u, MC_V0_STATUS_REJECT_OUT_OF_DOMAIN);
        return MC_V0_RULES_OK;
    }

    if (!config->has_tof_mount_height || settings->floor_band_m >= config->tof_mount_height) {
        init_rejected_decision(output, seq, ts_us, MC_V0_STATUS_REJECT_OUT_OF_DOMAIN);
        return MC_V0_RULES_OK;
    }

    double max_age = settings->has_max_age_s
                         ? settings->max_age_s
                         : (double)(config->latency_ticks + 1u) * config->dt;
    double age = input->tof_age_s;
    if (!input->has_tof_sample_tick ||
        age > max_age + 1e-12 ||
        ((double)ego_age_us / 1000000.0) > max_age + 1e-12) {
        init_rejected_decision(output, seq, ts_us, MC_V0_STATUS_REJECT_STALE_INPUT);
        return MC_V0_RULES_OK;
    }

    ray_lut lut;
    build_ray_lut(config, &lut);

    obstacle_ctx ctx;
    memset(&ctx, 0, sizeof(ctx));
    double columns[MC_V0_RULES_GRID_SIDE];
    uint8_t col_supported = 0u;
    for (size_t col = 0; col < MC_V0_RULES_GRID_SIDE; ++col) {
        columns[col] = config->max_range;
    }

    uint64_t supported_mask = 0u;
    for (size_t row = 0; row < MC_V0_RULES_GRID_SIDE; ++row) {
        for (size_t col = 0; col < MC_V0_RULES_GRID_SIDE; ++col) {
            size_t cell = row * MC_V0_RULES_GRID_SIDE + col;
            double rng = (double)input->tof_m[cell];
            int supported = input->tof_valid[cell] && (rng > 0.0) && (rng < config->max_range);
            if (!supported) {
                continue;
            }
            supported_mask |= (UINT64_C(1) << cell);
            col_supported |= (uint8_t)(1u << col);
            double drx = 0.0;
            double dry = 0.0;
            double drz = 0.0;
            ray_direction(&lut, row, col, &drx, &dry, &drz);
            double height = config->tof_mount_height + rng * drz;
            double floor_band = ray_floor_band(drz, config, settings);
            if (height < -floor_band) {
                init_rejected_decision(output, seq, ts_us, MC_V0_STATUS_REJECT_OUT_OF_DOMAIN);
                return MC_V0_RULES_OK;
            }
            if (height > floor_band) {
                ctx.current_obs_mask |= (UINT64_C(1) << cell);
                double horiz = rng * hypot(drx, dry);
                if (horiz < columns[col]) {
                    columns[col] = horiz;
                }
            }
        }
    }
    if (col_supported != 0xFFu) {
        init_rejected_decision(output, seq, ts_us, MC_V0_STATUS_REJECT_OUT_OF_DOMAIN);
        return MC_V0_RULES_OK;
    }

    if (settings->register_motion) {
        double reg_x = 0.0;
        double reg_y = 0.0;
        double reg_yaw = 0.0;
        if (!compute_registered_motion(input, config, &reg_x, &reg_y, &reg_yaw)) {
            init_rejected_decision(output, seq, ts_us, MC_V0_STATUS_REJECT_OUT_OF_DOMAIN);
            return MC_V0_RULES_OK;
        }
        ctx.registered_mode = 1u;
        ctx.reg_x = reg_x;
        ctx.reg_y = reg_y;
        ctx.reg_cos = cos(reg_yaw);
        ctx.reg_sin = sin(reg_yaw);

        double half_view = config->field_of_view * 0.5;
        uint8_t reg_col_supported = 0u;
        for (size_t col = 0; col < MC_V0_RULES_GRID_SIDE; ++col) {
            columns[col] = config->max_range;
        }
        for (size_t row = 0; row < MC_V0_RULES_GRID_SIDE; ++row) {
            for (size_t col = 0; col < MC_V0_RULES_GRID_SIDE; ++col) {
                size_t cell = row * MC_V0_RULES_GRID_SIDE + col;
                if ((supported_mask & (UINT64_C(1) << cell)) == 0u) {
                    continue;
                }
                double drx = 0.0;
                double dry = 0.0;
                double drz = 0.0;
                ray_direction(&lut, row, col, &drx, &dry, &drz);
                double rng = (double)input->tof_m[cell];
                double dx = rng * drx - ctx.reg_x;
                double dy = rng * dry - ctx.reg_y;
                double cx = dx * ctx.reg_cos + dy * ctx.reg_sin;
                double cy = -dx * ctx.reg_sin + dy * ctx.reg_cos;
                double dist = hypot(cx, cy);
                double bearing = atan2(cy, cx);
                if (dist > 0.0 && fabs(bearing) <= half_view + 1e-12) {
                    double mapped = rint((half_view - bearing) * 7.0 / config->field_of_view);
                    int col_idx = (mapped < 0.0) ? 0 : (mapped > 7.0 ? 7 : (int)mapped);
                    reg_col_supported |= (uint8_t)(1u << (unsigned)col_idx);
                    if ((ctx.current_obs_mask & (UINT64_C(1) << cell)) != 0u &&
                        dist < columns[col_idx]) {
                        columns[col_idx] = dist;
                    }
                }
            }
        }
        if (reg_col_supported != 0xFFu) {
            init_rejected_decision(output, seq, ts_us, MC_V0_STATUS_REJECT_OUT_OF_DOMAIN);
            return MC_V0_RULES_OK;
        }
    }

    init_blindspot_history(input, config, settings, &lut, &ctx);

    double sectors[3];
    sectors[0] = fmin(columns[0], fmin(columns[1], columns[2]));
    sectors[1] = fmin(fmin(columns[2], columns[3]), fmin(columns[4], columns[5]));
    sectors[2] = fmin(columns[5], fmin(columns[6], columns[7]));

    double speed = fmin((double)input->ego[0], config->max_speed);
    double current_turn = clamp_val((double)input->ego[1],
                                    -config->max_turn_rate,
                                    config->max_turn_rate);
    double envelope = stopping_envelope_m(speed, age, config);
    if (!isfinite(envelope) || envelope >= config->max_range) {
        init_rejected_decision(output, seq, ts_us, MC_V0_STATUS_REJECT_OUT_OF_DOMAIN);
        return MC_V0_RULES_OK;
    }

    uint32_t ref_tick = settings->register_motion ? input->tick : input->tof_sample_tick;
    if (memory != NULL) {
        memory_prepare(memory, input, config, ref_tick);
        ctx.memory = memory;
    }

    double reaction_s = age + config->dt;
    double clearance_radius = config->radius + 4.0 * config->noise_std;

    uint8_t blocked = sweep_polyline_clear(input, config, &lut, &ctx,
                                           speed, current_turn, 0.0,
                                           reaction_s, 0.0, 0.35, clearance_radius)
                          ? 0u
                          : 1u;

    uint8_t tier = 0u;
    if (!blocked) {
        for (uint8_t cand = 1u; cand <= 3u; ++cand) {
            double momentum_speed = fmax(speed, config->max_speed * (double)cand / 3.0);
            if (stopping_envelope_m(momentum_speed, age, config) >= config->max_range) {
                break;
            }
            if (sweep_polyline_clear(input, config, &lut, &ctx,
                                     momentum_speed, current_turn, 0.0,
                                     reaction_s, 0.0, 0.35, clearance_radius)) {
                tier = cand;
            }
        }
    }

    double goal_x = (double)input->ego[2];
    double goal_y = (double)input->ego[3];
    double goal_dist = hypot(goal_x, goal_y);
    double bearing = atan2(goal_y, goal_x);

    double lookahead_speed = fmax(speed, config->max_speed * 2.0 / 3.0);
    double stop_dist = fmax(0.0, stopping_envelope_m(lookahead_speed, age, config) - config->radius);
    double avoidance_radius = clearance_radius + 0.12;
    double goal_horizon = fmax(stop_dist, goal_dist);
    double centre_lookahead =
        fmax(stop_dist, fmin(0.95, fmin(goal_horizon, config->max_range - avoidance_radius)));
    double side_lookahead =
        fmax(stop_dist, fmin(0.85, fmin(goal_horizon, config->max_range - avoidance_radius)));
    double centre_turn =
        (fabs(bearing) <= config->field_of_view / 6.0)
            ? clamp_val(2.0 * bearing, -config->max_turn_rate, config->max_turn_rate)
            : 0.0;

    const double maneuver_turns[3] = {
        config->max_turn_rate,
        centre_turn,
        -config->max_turn_rate,
    };
    const double maneuver_horizons[3] = {
        side_lookahead,
        centre_lookahead,
        side_lookahead,
    };

    uint8_t avoid_mask = 0u;
    uint8_t clear_mask = 0u;
    static const uint8_t eval_order[3] = {1u, 0u, 2u};
    for (size_t e = 0; e < 3u; ++e) {
        uint8_t sec = eval_order[e];
        if (sec == 1u && (blocked || tier == 0u)) {
            continue;
        }
        int brake_ok = sweep_polyline_clear(input, config, &lut, &ctx,
                                            lookahead_speed, current_turn,
                                            maneuver_turns[sec], reaction_s,
                                            0.0, 0.35, clearance_radius);
        if (!brake_ok) {
            continue;
        }
        int avoid_ok = sweep_polyline_clear(input, config, &lut, &ctx,
                                            lookahead_speed, current_turn,
                                            maneuver_turns[sec], reaction_s,
                                            maneuver_horizons[sec], 0.40,
                                            avoidance_radius);
        if (avoid_ok) {
            avoid_mask |= (uint8_t)(1u << sec);
            clear_mask |= (uint8_t)(1u << sec);
        } else {
            int tight_ok = sweep_polyline_clear(input, config, &lut, &ctx,
                                                lookahead_speed, current_turn,
                                                maneuver_turns[sec], reaction_s,
                                                maneuver_horizons[sec], 0.40,
                                                clearance_radius);
            if (tight_ok) {
                clear_mask |= (uint8_t)(1u << sec);
            }
        }
    }

    uint8_t candidates = (avoid_mask != 0u) ? avoid_mask : clear_mask;
    const double headings[3] = {
        config->field_of_view / 3.0,
        0.0,
        -config->field_of_view / 3.0,
    };
    uint8_t sector = 3u;
    if (candidates != 0u) {
        if ((blocked || tier == 0u) &&
            candidates == ((1u << 0u) | (1u << 2u)) &&
            fabs(bearing) < 0.1) {
            sector = (sectors[0] >= sectors[2]) ? 0u : 2u;
        } else {
            int have_best = 0;
            uint8_t best_sec = 3u;
            double best_diff = 0.0;
            double best_clear = 0.0;
            for (size_t e = 0; e < 3u; ++e) {
                uint8_t sec = eval_order[e];
                if ((candidates & (1u << sec)) == 0u) {
                    continue;
                }
                double diff = fabs(bearing - headings[sec]);
                double clr = sectors[sec];
                if (!have_best ||
                    diff < best_diff ||
                    (diff == best_diff && clr > best_clear)) {
                    have_best = 1;
                    best_sec = sec;
                    best_diff = diff;
                    best_clear = clr;
                }
            }
            sector = best_sec;
        }
    } else {
        int left_ok = sectors[0] > clearance_radius;
        int right_ok = sectors[2] > clearance_radius;
        if (left_ok && right_ok) {
            sector = (sectors[0] >= sectors[2]) ? 0u : 2u;
        } else if (left_ok) {
            sector = 0u;
        } else if (right_ok) {
            sector = 2u;
        } else {
            sector = 3u;
        }
    }

    if (!blocked && tier > 0u && (sector == 0u || sector == 2u)) {
        double turn_choice = (sector == 0u) ? config->max_turn_rate : -config->max_turn_rate;
        uint8_t safe_tier = 0u;
        for (uint8_t cand = 1u; cand <= tier; ++cand) {
            double cand_speed = fmax(speed, config->max_speed * (double)cand / 3.0);
            if (sweep_polyline_clear(input, config, &lut, &ctx,
                                     cand_speed, current_turn, turn_choice,
                                     reaction_s, 0.0, 0.35, clearance_radius)) {
                safe_tier = cand;
            }
        }
        tier = safe_tier;
    }

    if (memory != NULL) {
        memory_ingest(memory, input, config, ref_tick, &lut, &ctx);
    }

    memset(output, 0, sizeof(*output));
    output->sequence = seq;
    output->timestamp_us = ts_us;
    output->latency_us = 0u;
    output->status = MC_V0_STATUS_OK;
    output->model_version = MC_V0_RULES_MODEL_VERSION;
    output->catalogue_version = MC_V0_RULES_CATALOGUE_VERSION;
    output->answer_mask = MC_V0_RULES_ANSWER_MASK;

    static const uint8_t q_types[3] = {
        MC_V0_TYPE_NOUL,
        MC_V0_TYPE_CHOICE,
        MC_V0_TYPE_SCORE,
    };
    static const uint8_t q_counts[3] = {
        MC_V0_PATH_BLOCKED_OPTION_COUNT,
        MC_V0_CLEAR_SECTOR_OPTION_COUNT,
        MC_V0_SPEED_TIER_OPTION_COUNT,
    };
    static const float q_conf[3] = {-1.0f, 1.0f, 1.0f};
    const uint8_t selections[3] = {blocked, sector, tier};
    for (size_t q = 0; q < 3u; ++q) {
        mc_v0_answer *ans = &output->answers[q];
        ans->question_id = (uint8_t)(q + 1u);
        ans->answer_type = q_types[q];
        ans->selected = selections[q];
        ans->option_count = q_counts[q];
        ans->confidence = q_conf[q];
        ans->probabilities[selections[q]] = 1.0f;
    }
    return MC_V0_RULES_OK;
}

mc_v0_result mc_v0_rules_host_action(const uint8_t *state_frame,
                                     size_t state_length,
                                     const uint8_t *decision_frame,
                                     size_t decision_length,
                                     const mc_v0_rules_config *config,
                                     const mc_v0_rules_settings *settings,
                                     mc_v0_host_action *output) {
    if (output == NULL || !valid_config(config) || !valid_settings(settings)) {
        return MC_V0_ERROR_ARGUMENT;
    }
    output->speed_m_s = 0.0;
    output->turn_rate_rad_s = 0.0;
    output->admitted = 0u;

    if (state_frame == NULL || decision_frame == NULL) {
        return MC_V0_RULES_OK;
    }

    mc_v0_state state = {0};
    mc_v0_decision decision = {0};
    if (mc_v0_decode_state(state_frame, state_length, &state) != MC_V0_DECODE_OK ||
        mc_v0_decode_decision(decision_frame, decision_length, &decision) != MC_V0_DECODE_OK) {
        return MC_V0_RULES_OK;
    }

    double max_age = settings->has_max_age_s
                         ? settings->max_age_s
                         : (double)(config->latency_ticks + 1u) * config->dt;
    uint32_t max_age_us = state.ages_us[0];
    if (state.ages_us[1] > max_age_us) {
        max_age_us = state.ages_us[1];
    }
    if (state.ages_us[2] > max_age_us) {
        max_age_us = state.ages_us[2];
    }

    if (decision.status != MC_V0_STATUS_OK ||
        decision.catalogue_version != MC_V0_RULES_CATALOGUE_VERSION ||
        decision.answer_mask != MC_V0_RULES_ANSWER_MASK ||
        decision.sequence != state.sequence ||
        decision.timestamp_us != state.timestamp_us ||
        (state.validity & UINT16_C(7)) != UINT16_C(7) ||
        ((double)max_age_us / 1000000.0) > max_age + 1e-12) {
        return MC_V0_RULES_OK;
    }

    uint8_t blocked = decision.answers[0].selected;
    uint8_t sector = decision.answers[1].selected;
    uint8_t tier = decision.answers[2].selected;
    if (sector == MC_V0_CLEAR_SECTOR_NONE) {
        return MC_V0_RULES_OK;
    }

    double goal_x = (double)state.goal_m[0];
    double goal_y = (double)state.goal_m[1];
    double bearing = atan2(goal_y, goal_x);
    double goal_dist = hypot(goal_x, goal_y);

    double turn = 0.0;
    if (sector == MC_V0_CLEAR_SECTOR_LEFT) {
        turn = config->max_turn_rate;
    } else if (sector == MC_V0_CLEAR_SECTOR_RIGHT) {
        turn = -config->max_turn_rate;
    } else if (fabs(bearing) <= config->field_of_view / 6.0) {
        turn = clamp_val(2.0 * bearing, -config->max_turn_rate, config->max_turn_rate);
    } else {
        turn = 0.0;
    }

    double speed = 0.0;
    if (!blocked && tier > 0u) {
        double tier_speed = config->max_speed * (double)tier / 3.0;
        if (sector == MC_V0_CLEAR_SECTOR_LEFT || sector == MC_V0_CLEAR_SECTOR_RIGHT) {
            tier_speed = fmin(tier_speed, config->max_speed * 2.0 / 3.0);
        }
        speed = fmin(tier_speed, goal_dist);
    }

    output->speed_m_s = speed;
    output->turn_rate_rad_s = turn;
    output->admitted = 1u;
    return MC_V0_RULES_OK;
}
