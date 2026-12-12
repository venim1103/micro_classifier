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

#if defined(__GNUC__) || defined(__clang__)
#define MC_NOINLINE __attribute__((noinline))
#else
#define MC_NOINLINE
#endif

#define MC_V0_RULES_HISTORY_SLOTS (MC_V0_RULES_HISTORY_TICKS - UINT32_C(1))
#define MC_V0_RULES_POLYLINE_BATCH_CAP UINT32_C(9)

static const double k_pi = 3.14159265358979323846;
static const double k_two_pi = 6.28318530717958647692;
static const double k_step_cap = 0.05;
static const double k_memory_max_range_m = 1.6;
static const double k_memory_min_x_m = -0.60;
static const double k_memory_merge_dist_sq = 0.08 * 0.08;
static const double k_flank_front_rad = 55.0 * (3.14159265358979323846 / 180.0);
static const double k_flank_mid_rad = 95.0 * (3.14159265358979323846 / 180.0);
static const double k_flank_rear_rad = 160.0 * (3.14159265358979323846 / 180.0);
static const double k_flank_hull_min_x_m = -0.40;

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
    double rel_x[MC_V0_RULES_HISTORY_SLOTS];
    double rel_y[MC_V0_RULES_HISTORY_SLOTS];
    double rel_cos[MC_V0_RULES_HISTORY_SLOTS];
    double rel_sin[MC_V0_RULES_HISTORY_SLOTS];
    uint64_t current_obs_mask;
    uint64_t blindspot_mask[MC_V0_RULES_HISTORY_SLOTS];
    const mc_v0_rules_memory *memory;
    uint8_t capture_slot[MC_V0_RULES_HISTORY_SLOTS];
    uint8_t registered_mode;
} obstacle_ctx;

typedef struct {
    double px[MC_V0_RULES_POLYLINE_BATCH_CAP];
    double py[MC_V0_RULES_POLYLINE_BATCH_CAP];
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

static float clamp_f32(float value, float low, float high) {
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

static MC_NOINLINE void integrate_pose(double *x, double *y, double *yaw,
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

static size_t pop_lsb_cell(uint64_t *mask) {
    uint64_t m = *mask;
    uint32_t lo = (uint32_t)m;
    size_t cell = 0u;
    uint32_t v = lo;
    if (lo == 0u) {
        cell = 32u;
        v = (uint32_t)(m >> 32u);
    }
    while (v != 0u && (v & 1u) == 0u) {
        v >>= 1u;
        ++cell;
    }
    *mask = m & (m - UINT64_C(1));
    return cell;
}

static void transform_2d(double x, double y, double px, double py,
                         double rc, double rs, double *ox, double *oy) {
    double dx = x - px;
    double dy = y - py;
    *ox = dx * rc + dy * rs;
    *oy = -dx * rs + dy * rc;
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

static void cell_to_xy(const ray_lut *lut, size_t cell, float range_f,
                       double *ox, double *oy) {
    size_t row = cell / MC_V0_RULES_GRID_SIDE;
    size_t col = cell % MC_V0_RULES_GRID_SIDE;
    double fwd = lut->cos_a[row] * lut->cos_a[col];
    double left = lut->cos_a[row] * lut->sin_a[col];
    double up = lut->sin_a[row];
    double drx = lut->pitch_cos * fwd + lut->pitch_sin * up;
    double rng = (double)range_f;
    *ox = rng * drx;
    *oy = rng * left;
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

static MC_NOINLINE int validate_input_and_state(const mc_v0_rules_input *input,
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

static MC_NOINLINE int validate_history_ego_base(const mc_v0_rules_input *input,
                                                 const mc_v0_rules_config *config) {
    uint32_t n = config->history_ticks;
    if (!input->has_history || input->history_count != n ||
        n == 0u || n > MC_V0_RULES_HISTORY_TICKS) {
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
    return 1;
}

static int history_ego_bounds_ok(const mc_v0_rules_input *input,
                                 const mc_v0_rules_config *config,
                                 uint32_t start_slot) {
    uint32_t n = config->history_ticks;
    double speed_lim = fmax(config->max_speed, (double)(float)config->max_speed);
    double turn_lim = fmax(config->max_turn_rate, (double)(float)config->max_turn_rate);
    for (uint32_t slot = start_slot; slot < n; ++slot) {
        double v = (double)input->history_ego[slot][0];
        double w = (double)input->history_ego[slot][1];
        if (v < 0.0 || v > speed_lim || fabs(w) > turn_lim) {
            return 0;
        }
    }
    return 1;
}

static int compute_registered_motion(const mc_v0_rules_input *input,
                                     const mc_v0_rules_config *config,
                                     double *pos_x, double *pos_y, double *yaw) {
    uint32_t n = config->history_ticks;
    uint32_t age_ticks = input->tick - input->tof_sample_tick;
    if (config->odometry_latency_ticks != 0u ||
        input->ego_sample_tick != input->tick ||
        age_ticks >= n ||
        !is_close_val(input->time_s, (double)input->tick * config->dt, 1e-6, 1e-9) ||
        !validate_history_ego_base(input, config)) {
        return 0;
    }
    for (uint32_t slot = n - 1u - age_ticks; slot < n; ++slot) {
        if (!input->history_valid[slot]) {
            return 0;
        }
    }
    if (!history_ego_bounds_ok(input, config, n - age_ticks)) {
        return 0;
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

static MC_NOINLINE void init_blindspot_history(const mc_v0_rules_input *input,
                                               const mc_v0_rules_config *config,
                                               const mc_v0_rules_settings *settings,
                                               const ray_lut *lut,
                                               obstacle_ctx *ctx) {
    uint32_t n = config->history_ticks;
    if (input->ego_sample_tick > input->tick || !validate_history_ego_base(input, config)) {
        return;
    }
    uint32_t ego_lag_ticks = input->tick - input->ego_sample_tick;
    for (uint32_t slot = 0u; slot < n; ++slot) {
        for (size_t cell = 0u; cell < MC_V0_RULES_GRID_CELLS; ++cell) {
            if (input->history_tof_valid[slot][cell] > 1u ||
                !isfinite(input->history_tof_m[slot][cell])) {
                return;
            }
        }
    }
    for (size_t cell = 0u; cell < MC_V0_RULES_GRID_CELLS; ++cell) {
        if (input->history_tof_m[n - 1u][cell] != input->tof_m[cell] ||
            input->history_tof_valid[n - 1u][cell] != input->tof_valid[cell]) {
            return;
        }
    }
    uint32_t first_valid = n;
    for (uint32_t slot = 0u; slot < n; ++slot) {
        if (input->history_valid[slot]) {
            if (first_valid == n) {
                first_valid = slot;
            }
        } else if (first_valid != n) {
            /* Non-contiguous valid mask */
            return;
        }
    }
    if (first_valid == n || !history_ego_bounds_ok(input, config, first_valid)) {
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

    for (uint32_t start = first_valid; start < ref_slot; ++start) {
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
            for (size_t cell = 0u; cell < MC_V0_RULES_GRID_CELLS; ++cell) {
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
        for (size_t row = 0u; row < MC_V0_RULES_GRID_SIDE; ++row) {
            for (size_t col = 0u; col < MC_V0_RULES_GRID_SIDE; ++col) {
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
                double in_x = 0.0;
                double in_y = 0.0;
                transform_2d(rng * drx, rng * dry, rx0, ry0, rc, rs, &in_x, &in_y);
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

static MC_NOINLINE int mask_clears_batch(uint64_t mask,
                                         const float *ranges,
                                         const ray_lut *lut,
                                         int use_transform,
                                         double px, double py, double rc, double rs,
                                         const polyline_batch *batch,
                                         double radius_sq) {
    while (mask != 0u) {
        size_t cell = pop_lsb_cell(&mask);
        double ox = 0.0;
        double oy = 0.0;
        cell_to_xy(lut, cell, ranges[cell], &ox, &oy);
        if (use_transform) {
            transform_2d(ox, oy, px, py, rc, rs, &ox, &oy);
        }
        if (!point_clears_batch(ox, oy, batch, radius_sq)) {
            return 0;
        }
    }
    return 1;
}

static MC_NOINLINE int batch_clears_all_obstacles(const mc_v0_rules_input *input,
                                                  const mc_v0_rules_config *config,
                                                  const ray_lut *lut,
                                                  const obstacle_ctx *ctx,
                                                  const polyline_batch *batch,
                                                  double radius_sq) {
    if (!mask_clears_batch(ctx->current_obs_mask, input->tof_m, lut,
                           (int)ctx->registered_mode,
                           ctx->reg_x, ctx->reg_y, ctx->reg_cos, ctx->reg_sin,
                           batch, radius_sq)) {
        return 0;
    }

    uint32_t limit = (config->history_ticks > 0u &&
                      config->history_ticks <= MC_V0_RULES_HISTORY_TICKS)
                         ? (config->history_ticks - 1u)
                         : 0u;
    for (uint32_t slot = 0u; slot < limit; ++slot) {
        uint64_t hmask = ctx->blindspot_mask[slot];
        if (hmask == 0u) {
            continue;
        }
        uint8_t cap = ctx->capture_slot[slot];
        if (cap >= MC_V0_RULES_HISTORY_SLOTS) {
            continue;
        }
        if (!mask_clears_batch(hmask, input->history_tof_m[slot], lut, 1,
                               ctx->rel_x[cap], ctx->rel_y[cap],
                               ctx->rel_cos[cap], ctx->rel_sin[cap],
                               batch, radius_sq)) {
            return 0;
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

static size_t step_count_for(double duration) {
    double raw = ceil(duration / k_step_cap);
    if (!isfinite(raw) || raw < 1.0) {
        return 1u;
    }
    return (size_t)raw;
}

static MC_NOINLINE int sweep_arc_phase(double *x, double *y, double *yaw, double *v,
                                       double turn, double duration, double decel,
                                       int *emitted, polyline_batch *batch,
                                       const mc_v0_rules_input *input,
                                       const mc_v0_rules_config *config,
                                       const ray_lut *lut,
                                       const obstacle_ctx *ctx,
                                       double radius_sq) {
    size_t steps = step_count_for(duration);
    double dt = duration / (double)steps;
    for (size_t s = 0u; s < steps; ++s) {
        double step_v = *v;
        if (decel > 0.0) {
            step_v = fmax(0.0, *v - 0.5 * decel * dt);
        }
        integrate_pose(x, y, yaw, step_v, turn, dt);
        if (decel > 0.0) {
            *v = fmax(0.0, *v - decel * dt);
        }
        *emitted = 1;
        batch->px[batch->count] = *x;
        batch->py[batch->count] = *y;
        ++batch->count;
        if (batch->count == MC_V0_RULES_POLYLINE_BATCH_CAP) {
            if (!batch_clears_all_obstacles(input, config, lut, ctx, batch, radius_sq)) {
                return 0;
            }
            batch->px[0] = *x;
            batch->py[0] = *y;
            batch->count = 1u;
        }
    }
    return 1;
}

static MC_NOINLINE int sweep_polyline_clear(const mc_v0_rules_input *input,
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
        if (!sweep_arc_phase(&x, &y, &yaw, &v, current_turn, reaction_s, 0.0,
                             &emitted, &batch, input, config, lut, ctx, radius_sq)) {
            return 0;
        }
    } else if (reaction_s > 0.0 && current_turn != 0.0) {
        yaw = wrap_angle(yaw + current_turn * reaction_s);
    }

    if (lookahead_m <= 0.0) {
        double braking_s = v / config->acceleration;
        if (braking_s > 0.0) {
            if (!sweep_arc_phase(&x, &y, &yaw, &v, braking_turn, braking_s,
                                 config->acceleration, &emitted, &batch,
                                 input, config, lut, ctx, radius_sq)) {
                return 0;
            }
        }
    } else {
        double probe_speed = fmax(v, config->max_speed * 2.0 / 3.0);
        double remaining = fmax(0.0, lookahead_m - v * reaction_s);
        if (braking_turn != 0.0 && remaining > 0.0) {
            double turn_time = fmin(lookahead_turn_s, remaining / probe_speed);
            if (!sweep_arc_phase(&x, &y, &yaw, &probe_speed, braking_turn, turn_time,
                                 0.0, &emitted, &batch, input, config, lut, ctx,
                                 radius_sq)) {
                return 0;
            }
            remaining = fmax(0.0, remaining - probe_speed * turn_time);
        }
        if (remaining > 0.0) {
            double straight_time = remaining / probe_speed;
            if (!sweep_arc_phase(&x, &y, &yaw, &probe_speed, 0.0, straight_time,
                                 0.0, &emitted, &batch, input, config, lut, ctx,
                                 radius_sq)) {
                return 0;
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
    if (start_slot >= n || !validate_history_ego_base(input, config)) {
        return 0;
    }
    for (uint32_t slot = start_slot; slot < n; ++slot) {
        if (!input->history_valid[slot]) {
            return 0;
        }
    }
    return history_ego_bounds_ok(input, config, start_slot);
}

static MC_NOINLINE void memory_prepare(mc_v0_rules_memory *memory,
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
            transform_2d(ox, oy, px, py, rc, rs, &nx, &ny);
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

static MC_NOINLINE void ingest_mask_to_memory(mc_v0_rules_memory *memory,
                                              uint64_t mask,
                                              const float *ranges,
                                              const ray_lut *lut,
                                              int use_transform,
                                              double px, double py, double rc, double rs,
                                              uint32_t seen_tick,
                                              double max_mem_range) {
    while (mask != 0u) {
        size_t cell = pop_lsb_cell(&mask);
        double ox = 0.0;
        double oy = 0.0;
        cell_to_xy(lut, cell, ranges[cell], &ox, &oy);
        if (use_transform) {
            transform_2d(ox, oy, px, py, rc, rs, &ox, &oy);
        }
        if (ox >= k_memory_min_x_m && hypot(ox, oy) < max_mem_range) {
            memory_insert(memory, ox, oy, seen_tick);
        }
    }
}

static MC_NOINLINE void memory_ingest(mc_v0_rules_memory *memory,
                                      const mc_v0_rules_input *input,
                                      const mc_v0_rules_config *config,
                                      uint32_t ref_tick,
                                      const ray_lut *lut,
                                      const obstacle_ctx *ctx) {
    if (memory == NULL) {
        return;
    }
    double max_mem_range = fmin(config->max_range, k_memory_max_range_m);

    ingest_mask_to_memory(memory, ctx->current_obs_mask, input->tof_m, lut,
                          (int)ctx->registered_mode,
                          ctx->reg_x, ctx->reg_y, ctx->reg_cos, ctx->reg_sin,
                          ref_tick, max_mem_range);

    uint32_t n = config->history_ticks;
    uint32_t limit = (n > 0u && n <= MC_V0_RULES_HISTORY_TICKS) ? (n - 1u) : 0u;
    for (uint32_t slot = 0u; slot < limit; ++slot) {
        uint64_t hmask = ctx->blindspot_mask[slot];
        if (hmask == 0u) {
            continue;
        }
        uint8_t cap = ctx->capture_slot[slot];
        if (cap >= MC_V0_RULES_HISTORY_SLOTS) {
            continue;
        }
        uint32_t cap_back = (n - 1u) - (uint32_t)cap;
        uint32_t cap_tick = (input->tick >= cap_back) ? (input->tick - cap_back) : 0u;
        ingest_mask_to_memory(memory, hmask, input->history_tof_m[slot], lut, 1,
                              ctx->rel_x[cap], ctx->rel_y[cap],
                              ctx->rel_cos[cap], ctx->rel_sin[cap],
                              cap_tick, max_mem_range);
    }

    memory->last_tick = input->tick;
    memory->last_ref_tick = ref_tick;
    memory->initialized = 1u;
}

static MC_NOINLINE int scan_current_frame(const mc_v0_rules_input *input,
                                          const mc_v0_rules_config *config,
                                          const mc_v0_rules_settings *settings,
                                          const ray_lut *lut,
                                          obstacle_ctx *ctx,
                                          double sectors[3]) {
    double columns[MC_V0_RULES_GRID_SIDE];
    uint8_t col_supported = 0u;
    for (size_t col = 0u; col < MC_V0_RULES_GRID_SIDE; ++col) {
        columns[col] = config->max_range;
    }

    uint64_t supported_mask = 0u;
    for (size_t row = 0u; row < MC_V0_RULES_GRID_SIDE; ++row) {
        for (size_t col = 0u; col < MC_V0_RULES_GRID_SIDE; ++col) {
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
            ray_direction(lut, row, col, &drx, &dry, &drz);
            double height = config->tof_mount_height + rng * drz;
            double floor_band = ray_floor_band(drz, config, settings);
            if (height < -floor_band) {
                return 0;
            }
            if (height > floor_band) {
                ctx->current_obs_mask |= (UINT64_C(1) << cell);
                double horiz = rng * hypot(drx, dry);
                if (horiz < columns[col]) {
                    columns[col] = horiz;
                }
            }
        }
    }
    if (col_supported != 0xFFu) {
        return 0;
    }

    if (settings->register_motion) {
        double reg_x = 0.0;
        double reg_y = 0.0;
        double reg_yaw = 0.0;
        if (!compute_registered_motion(input, config, &reg_x, &reg_y, &reg_yaw)) {
            return 0;
        }
        ctx->registered_mode = 1u;
        ctx->reg_x = reg_x;
        ctx->reg_y = reg_y;
        ctx->reg_cos = cos(reg_yaw);
        ctx->reg_sin = sin(reg_yaw);

        double half_view = config->field_of_view * 0.5;
        uint8_t reg_col_supported = 0u;
        for (size_t col = 0u; col < MC_V0_RULES_GRID_SIDE; ++col) {
            columns[col] = config->max_range;
        }
        uint64_t smask = supported_mask;
        while (smask != 0u) {
            size_t cell = pop_lsb_cell(&smask);
            double ox = 0.0;
            double oy = 0.0;
            cell_to_xy(lut, cell, input->tof_m[cell], &ox, &oy);
            double cx = 0.0;
            double cy = 0.0;
            transform_2d(ox, oy, ctx->reg_x, ctx->reg_y, ctx->reg_cos, ctx->reg_sin, &cx, &cy);
            double dist = hypot(cx, cy);
            double bearing = atan2(cy, cx);
            if (dist > 0.0 && fabs(bearing) <= half_view + 1e-12) {
                double mapped = rint((half_view - bearing) * 7.0 / config->field_of_view);
                int col_idx = (mapped < 0.0) ? 0 : (mapped > 7.0 ? 7 : (int)mapped);
                reg_col_supported |= (uint8_t)(1u << (unsigned)col_idx);
                if ((ctx->current_obs_mask & (UINT64_C(1) << cell)) != 0u &&
                    dist < columns[col_idx]) {
                    columns[col_idx] = dist;
                }
            }
        }
        if (reg_col_supported != 0xFFu) {
            return 0;
        }
    }

    sectors[0] = fmin(columns[0], fmin(columns[1], columns[2]));
    sectors[1] = fmin(fmin(columns[2], columns[3]), fmin(columns[4], columns[5]));
    sectors[2] = fmin(columns[5], fmin(columns[6], columns[7]));
    return 1;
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
    double sectors[3];
    if (!scan_current_frame(input, config, settings, &lut, &ctx, sectors)) {
        init_rejected_decision(output, seq, ts_us, MC_V0_STATUS_REJECT_OUT_OF_DOMAIN);
        return MC_V0_RULES_OK;
    }

    init_blindspot_history(input, config, settings, &lut, &ctx);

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

    uint8_t avoid_mask = 0u;
    uint8_t clear_mask = 0u;
    static const uint8_t eval_order[3] = {1u, 0u, 2u};
    for (size_t e = 0u; e < 3u; ++e) {
        uint8_t sec = eval_order[e];
        if (sec == 1u && (blocked || tier == 0u)) {
            continue;
        }
        double man_turn =
            (sec == 1u) ? centre_turn : ((sec == 0u) ? config->max_turn_rate : -config->max_turn_rate);
        double man_horizon = (sec == 1u) ? centre_lookahead : side_lookahead;
        int brake_ok = sweep_polyline_clear(input, config, &lut, &ctx,
                                            lookahead_speed, current_turn,
                                            man_turn, reaction_s,
                                            0.0, 0.35, clearance_radius);
        if (!brake_ok) {
            continue;
        }
        int avoid_ok = sweep_polyline_clear(input, config, &lut, &ctx,
                                            lookahead_speed, current_turn,
                                            man_turn, reaction_s,
                                            man_horizon, 0.40,
                                            avoidance_radius);
        if (avoid_ok) {
            avoid_mask |= (uint8_t)(1u << sec);
            clear_mask |= (uint8_t)(1u << sec);
        } else {
            int tight_ok = sweep_polyline_clear(input, config, &lut, &ctx,
                                                lookahead_speed, current_turn,
                                                man_turn, reaction_s,
                                                man_horizon, 0.40,
                                                clearance_radius);
            if (tight_ok) {
                clear_mask |= (uint8_t)(1u << sec);
            }
        }
    }

    uint8_t candidates = (avoid_mask != 0u) ? avoid_mask : clear_mask;
    double third_fov = config->field_of_view / 3.0;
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
            for (size_t e = 0u; e < 3u; ++e) {
                uint8_t sec = eval_order[e];
                if ((candidates & (1u << sec)) == 0u) {
                    continue;
                }
                double sec_heading =
                    (sec == 1u) ? 0.0 : ((sec == 0u) ? third_fov : -third_fov);
                double diff = fabs(bearing - sec_heading);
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

static void flank_accumulate(float summary[MC_V0_FLANK_BINS],
                             double px, double py,
                             double max_mem_range, double radius) {
    double dist = hypot(px, py);
    if (!isfinite(dist) || dist >= max_mem_range) {
        return;
    }
    double brg = atan2(py, px);
    double abs_brg = fabs(brg);
    if (!isfinite(abs_brg) || abs_brg > k_flank_rear_rad || py == 0.0) {
        return;
    }
    size_t side_offset = (py > 0.0) ? 0u : 4u;
    float closeness = (float)clamp_val(1.0 - dist / max_mem_range, 0.0, 1.0);
    size_t b_idx = side_offset + ((abs_brg <= k_flank_front_rad)
                                      ? 0u
                                      : ((abs_brg <= k_flank_mid_rad) ? 1u : 2u));
    if (closeness > summary[b_idx]) {
        summary[b_idx] = closeness;
    }
    if (px >= k_flank_hull_min_x_m) {
        float hull_closeness = (float)clamp_val(1.0 - (dist - radius), 0.0, 1.0);
        size_t h_idx = side_offset + 3u;
        if (hull_closeness > summary[h_idx]) {
            summary[h_idx] = hull_closeness;
        }
    }
}

mc_v0_result mc_v0_rules_flank_update(const mc_v0_rules_input *input,
                                      const mc_v0_rules_config *config,
                                      const mc_v0_rules_settings *settings,
                                      mc_v0_rules_memory *memory,
                                      float *summary_out) {
    if (input == NULL || memory == NULL || summary_out == NULL ||
        !valid_config(config) || !valid_settings(settings) ||
        input->has_tof_sample_tick > 1u || input->has_history > 1u ||
        input->ego_sample_tick > input->tick ||
        (input->has_tof_sample_tick && input->tof_sample_tick > input->tick)) {
        return MC_V0_ERROR_ARGUMENT;
    }
    for (size_t i = 0u; i < MC_V0_FLANK_BINS; ++i) {
        summary_out[i] = 0.0f;
    }
    if (!config->has_tof_mount_height ||
        settings->floor_band_m >= config->tof_mount_height) {
        return MC_V0_RULES_OK;
    }
    for (size_t k = 0u; k < 4u; ++k) {
        if (!isfinite(input->ego[k])) {
            return MC_V0_RULES_OK;
        }
    }

    ray_lut lut;
    build_ray_lut(config, &lut);

    obstacle_ctx ctx;
    memset(&ctx, 0, sizeof(ctx));

    for (size_t row = 0u; row < MC_V0_RULES_GRID_SIDE; ++row) {
        for (size_t col = 0u; col < MC_V0_RULES_GRID_SIDE; ++col) {
            size_t cell = row * MC_V0_RULES_GRID_SIDE + col;
            if (!input->tof_valid[cell] || !isfinite(input->tof_m[cell])) {
                continue;
            }
            double rng = (double)input->tof_m[cell];
            if (rng <= 0.0 || rng >= config->max_range) {
                continue;
            }
            double drx = 0.0;
            double dry = 0.0;
            double drz = 0.0;
            ray_direction(&lut, row, col, &drx, &dry, &drz);
            double height = config->tof_mount_height + rng * drz;
            if (height > ray_floor_band(drz, config, settings)) {
                ctx.current_obs_mask |= (UINT64_C(1) << cell);
            }
        }
    }

    if (input->has_tof_sample_tick) {
        init_blindspot_history(input, config, settings, &lut, &ctx);
    }

    uint32_t ref_tick = (settings->register_motion || !input->has_tof_sample_tick)
                            ? input->tick
                            : input->tof_sample_tick;
    memory_prepare(memory, input, config, ref_tick);

    double max_mem_range = fmin(config->max_range, k_memory_max_range_m);
    if (max_mem_range <= 0.0) {
        return MC_V0_RULES_OK;
    }

    for (uint32_t i = 0u; i < memory->count; ++i) {
        flank_accumulate(summary_out, memory->x[i], memory->y[i],
                         max_mem_range, config->radius);
    }

    uint32_t n = config->history_ticks;
    uint32_t limit = (n > 0u && n <= MC_V0_RULES_HISTORY_TICKS) ? (n - 1u) : 0u;
    for (uint32_t slot = 0u; slot < limit; ++slot) {
        uint64_t hmask = ctx.blindspot_mask[slot];
        if (hmask == 0u) {
            continue;
        }
        uint8_t cap = ctx.capture_slot[slot];
        if (cap >= MC_V0_RULES_HISTORY_SLOTS) {
            continue;
        }
        while (hmask != 0u) {
            size_t cell = pop_lsb_cell(&hmask);
            double ox = 0.0;
            double oy = 0.0;
            cell_to_xy(&lut, cell, input->history_tof_m[slot][cell], &ox, &oy);
            transform_2d(ox, oy, ctx.rel_x[cap], ctx.rel_y[cap],
                         ctx.rel_cos[cap], ctx.rel_sin[cap], &ox, &oy);
            flank_accumulate(summary_out, ox, oy, max_mem_range, config->radius);
        }
    }

    memory_ingest(memory, input, config, ref_tick, &lut, &ctx);
    return MC_V0_RULES_OK;
}

mc_v0_result mc_v0_rules_pack_history_flank(const mc_v0_rules_input *input,
                                            const mc_v0_rules_config *config,
                                            const mc_v0_rules_settings *settings,
                                            mc_v0_rules_memory *memory,
                                            float *inputs_out,
                                            size_t input_cap) {
    if (input == NULL || memory == NULL || inputs_out == NULL ||
        !valid_config(config) || !valid_settings(settings) ||
        input->has_tof_sample_tick > 1u || input->has_history > 1u ||
        input->ego_sample_tick > input->tick ||
        (input->has_tof_sample_tick && input->tof_sample_tick > input->tick)) {
        return MC_V0_ERROR_ARGUMENT;
    }
    if (input_cap < MC_V0_ROVER_HISTORY_FLANK_INPUTS) {
        return MC_V0_ERROR_LENGTH;
    }
    for (size_t k = 0u; k < 4u; ++k) {
        if (!isfinite(input->ego[k])) {
            return MC_V0_ERROR_DECISION;
        }
    }
    if (!isfinite(input->tof_age_s)) {
        return MC_V0_ERROR_DECISION;
    }

    float flank_bins[MC_V0_FLANK_BINS];
    mc_v0_result rc = mc_v0_rules_flank_update(input, config, settings, memory, flank_bins);
    if (rc != MC_V0_RULES_OK) {
        return rc;
    }

    float max_range_f = (float)config->max_range;
    for (size_t cell = 0u; cell < MC_V0_RULES_GRID_CELLS; ++cell) {
        int vf = (input->tof_valid[cell] != 0u && isfinite(input->tof_m[cell]));
        inputs_out[cell] = vf ? clamp_f32(input->tof_m[cell] / max_range_f, 0.0f, 1.0f) : 0.0f;
        inputs_out[64u + cell] = vf ? 1.0f : 0.0f;
    }

    uint32_t prior_slot = MC_V0_RULES_HISTORY_TICKS;
    if (input->has_history && input->history_count >= 2u &&
        input->history_count <= MC_V0_RULES_HISTORY_TICKS) {
        uint32_t prior_limit = input->history_count - 1u;
        for (uint32_t slot = 0u; slot < prior_limit; ++slot) {
            if (input->history_valid[slot] != 0u) {
                prior_slot = slot;
                break;
            }
        }
    }

    for (size_t cell = 0u; cell < MC_V0_RULES_GRID_CELLS; ++cell) {
        int cur_vf = (inputs_out[64u + cell] != 0.0f);
        float cur_n = inputs_out[cell];
        int prev_vf = cur_vf;
        float prev_n = cur_n;
        if (prior_slot < MC_V0_RULES_HISTORY_TICKS) {
            prev_vf = (input->history_tof_valid[prior_slot][cell] != 0u &&
                       isfinite(input->history_tof_m[prior_slot][cell]));
            prev_n = prev_vf
                         ? clamp_f32(input->history_tof_m[prior_slot][cell] / max_range_f,
                                     0.0f, 1.0f)
                         : 0.0f;
        }
        inputs_out[128u + cell] = prev_n;
        inputs_out[192u + cell] =
            (cur_vf && prev_vf) ? clamp_f32(cur_n - prev_n, -1.0f, 1.0f) : 0.0f;
    }

    for (size_t k = 0u; k < 4u; ++k) {
        inputs_out[256u + k] = input->ego[k];
    }
    inputs_out[260u] = (float)clamp_val(input->tof_age_s / 0.5, 0.0, 1.0);
    for (size_t i = 0u; i < MC_V0_FLANK_BINS; ++i) {
        inputs_out[261u + i] = flank_bins[i];
    }
    return MC_V0_RULES_OK;
}
