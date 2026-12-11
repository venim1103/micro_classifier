#include "micro_classifier_nn.h"
#include "micro_classifier_math.h"

#include <float.h>
#include <math.h>
#include <string.h>

#if defined(__FAST_MATH__) || (defined(__FINITE_MATH_ONLY__) && __FINITE_MATH_ONLY__ > 0)
#error "Neural trunk reference requires finite-value checks; fast math is unsupported"
#endif

_Static_assert(sizeof(float) == 4 && FLT_RADIX == 2 && FLT_MANT_DIG == 24 &&
               FLT_MAX_EXP == 128 && FLT_MIN_EXP == -125,
               "Neural trunk reference requires IEEE-754 binary32 float");
_Static_assert(DBL_MANT_DIG >= 53 && DBL_MAX_EXP >= 1024 && DBL_MIN_EXP <= -1021,
               "Neural trunk reference requires at least binary64 precision and range");

#if defined(__GNUC__) || defined(__clang__)
#define MC_NN_NOINLINE __attribute__((noinline))
#else
#define MC_NN_NOINLINE
#endif

static int finite_positive_f32(float value) {
    return isfinite(value) && value > 0.0f;
}

static int8_t clamp_q_i8(double rounded_plus_zp, int32_t q_min) {
    if (rounded_plus_zp <= (double)q_min) {
        return (int8_t)q_min;
    }
    if (rounded_plus_zp >= 127.0) {
        return (int8_t)127;
    }
    return (int8_t)(int32_t)rounded_plus_zp;
}

static int8_t quantize_f32_i8(float value, float scale, int8_t zero_point) {
    double q = rint((double)value / (double)scale) + (double)zero_point;
    return clamp_q_i8(q, -128);
}

static int tensor_elems_checked(uint16_t c, uint16_t h, uint16_t w, size_t *out_elems) {
    if (c == 0u || h == 0u || w == 0u) {
        return 0;
    }
    uint64_t prod = (uint64_t)c * (uint64_t)h * (uint64_t)w;
    if (prod > (uint64_t)MC_NN_MAX_TENSOR_ELEMS) {
        return 0;
    }
    *out_elems = (size_t)prod;
    return 1;
}

static mc_v0_result validate_layer(const mc_nn_layer_desc *layer, size_t expected_in_elems,
                                   float expected_in_scale, int8_t expected_in_zp,
                                   size_t *out_elems_ptr) {
    if (!finite_positive_f32(layer->in_scale) || !finite_positive_f32(layer->out_scale)) {
        return MC_V0_ERROR_DECISION;
    }
    if (layer->in_scale != expected_in_scale || layer->in_zero_point != expected_in_zp) {
        return MC_V0_ERROR_ARGUMENT;
    }
    size_t in_elems = 0u;
    size_t out_elems = 0u;
    if (!tensor_elems_checked(layer->in_c, layer->in_h, layer->in_w, &in_elems) ||
        !tensor_elems_checked(layer->out_c, layer->out_h, layer->out_w, &out_elems) ||
        in_elems != expected_in_elems) {
        return MC_V0_ERROR_ARGUMENT;
    }

    if (layer->op == (uint8_t)MC_NN_OP_CONV2D) {
        if (layer->activation > (uint8_t)MC_NN_ACT_RELU) {
            return MC_V0_ERROR_ARGUMENT;
        }
        if ((layer->k_h != 1u && layer->k_h != 3u) ||
            (layer->k_w != 1u && layer->k_w != 3u) ||
            (layer->stride_h != 1u && layer->stride_h != 2u) ||
            (layer->stride_w != 1u && layer->stride_w != 2u) ||
            layer->pad_h > 1u || layer->pad_w > 1u) {
            return MC_V0_ERROR_ARGUMENT;
        }
        if (layer->groups != 1u &&
            !(layer->groups == layer->in_c && layer->out_c == layer->in_c)) {
            return MC_V0_ERROR_ARGUMENT;
        }
        uint32_t padded_h = (uint32_t)layer->in_h + 2u * (uint32_t)layer->pad_h;
        uint32_t padded_w = (uint32_t)layer->in_w + 2u * (uint32_t)layer->pad_w;
        if (padded_h < layer->k_h || padded_w < layer->k_w) {
            return MC_V0_ERROR_ARGUMENT;
        }
        uint32_t exp_h = (padded_h - layer->k_h) / layer->stride_h + 1u;
        uint32_t exp_w = (padded_w - layer->k_w) / layer->stride_w + 1u;
        if (exp_h != layer->out_h || exp_w != layer->out_w) {
            return MC_V0_ERROR_ARGUMENT;
        }
        size_t in_per_group = (size_t)layer->in_c / (size_t)layer->groups;
        size_t expected_w =
            (size_t)layer->out_c * in_per_group * (size_t)layer->k_h * (size_t)layer->k_w;
        if (layer->weights == NULL || layer->biases == NULL ||
            layer->out_multipliers == NULL) {
            return MC_V0_ERROR_ARGUMENT;
        }
        if (layer->weight_count != expected_w || layer->bias_count != (size_t)layer->out_c ||
            layer->multiplier_count != (size_t)layer->out_c) {
            return MC_V0_ERROR_LENGTH;
        }
        for (size_t oc = 0u; oc < (size_t)layer->out_c; ++oc) {
            if (!finite_positive_f32(layer->out_multipliers[oc])) {
                return MC_V0_ERROR_DECISION;
            }
        }
    } else if (layer->op == (uint8_t)MC_NN_OP_AVGPOOL2D) {
        if (layer->activation != (uint8_t)MC_NN_ACT_NONE || layer->pad_h != 0u ||
            layer->pad_w != 0u || layer->groups != 0u || layer->out_c != layer->in_c ||
            layer->k_h == 0u || layer->k_w == 0u || layer->k_h > layer->in_h ||
            layer->k_w > layer->in_w || layer->stride_h == 0u || layer->stride_w == 0u) {
            return MC_V0_ERROR_ARGUMENT;
        }
        uint32_t exp_h = ((uint32_t)layer->in_h - layer->k_h) / layer->stride_h + 1u;
        uint32_t exp_w = ((uint32_t)layer->in_w - layer->k_w) / layer->stride_w + 1u;
        if (exp_h != layer->out_h || exp_w != layer->out_w) {
            return MC_V0_ERROR_ARGUMENT;
        }
        if (layer->weights != NULL || layer->weight_count != 0u ||
            layer->biases != NULL || layer->bias_count != 0u ||
            layer->out_multipliers != NULL || layer->multiplier_count != 0u) {
            return MC_V0_ERROR_ARGUMENT;
        }
    } else if (layer->op == (uint8_t)MC_NN_OP_LINEAR) {
        if (layer->activation > (uint8_t)MC_NN_ACT_RELU || layer->in_h != 1u ||
            layer->in_w != 1u || layer->out_h != 1u || layer->out_w != 1u ||
            layer->k_h != 0u || layer->k_w != 0u || layer->stride_h != 0u ||
            layer->stride_w != 0u || layer->pad_h != 0u || layer->pad_w != 0u ||
            layer->groups != 0u) {
            return MC_V0_ERROR_ARGUMENT;
        }
        size_t expected_w = (size_t)layer->out_c * (size_t)layer->in_c;
        if (layer->weights == NULL || layer->biases == NULL ||
            layer->out_multipliers == NULL) {
            return MC_V0_ERROR_ARGUMENT;
        }
        if (layer->weight_count != expected_w || layer->bias_count != (size_t)layer->out_c ||
            layer->multiplier_count != (size_t)layer->out_c) {
            return MC_V0_ERROR_LENGTH;
        }
        for (size_t oc = 0u; oc < (size_t)layer->out_c; ++oc) {
            if (!finite_positive_f32(layer->out_multipliers[oc])) {
                return MC_V0_ERROR_DECISION;
            }
        }
    } else {
        return MC_V0_ERROR_ARGUMENT;
    }

    *out_elems_ptr = out_elems;
    return MC_NN_OK;
}

mc_v0_result mc_nn_validate_model(const mc_nn_model_desc *model) {
    if (model == NULL) {
        return MC_V0_ERROR_ARGUMENT;
    }
    if (model->abi_version != MC_NN_ABI_VERSION || model->model_version == 0u ||
        model->layer_count == 0u || model->layer_count > MC_NN_MAX_LAYERS ||
        model->head_count == 0u || model->head_count > MC_NN_MAX_HEADS ||
        model->spatial_layer_count > model->layer_count ||
        model->grid_count == 0u || model->grid_count > MC_NN_MAX_TENSOR_ELEMS ||
        model->feature_count == 0u || model->feature_count > MC_NN_MAX_FEATURES ||
        model->layers == NULL || model->heads == NULL) {
        return MC_V0_ERROR_ARGUMENT;
    }
    if ((uint32_t)model->grid_count + (uint32_t)model->aux_count !=
        (uint32_t)model->input_count) {
        return MC_V0_ERROR_ARGUMENT;
    }
    if (!finite_positive_f32(model->input_scale) ||
        !finite_positive_f32(model->feature_scale)) {
        return MC_V0_ERROR_DECISION;
    }
    if ((model->input_mean == NULL) != (model->input_inv_std == NULL)) {
        return MC_V0_ERROR_ARGUMENT;
    }
    if (model->input_mean != NULL) {
        for (size_t i = 0u; i < (size_t)model->input_count; ++i) {
            if (!isfinite(model->input_mean[i]) ||
                !finite_positive_f32(model->input_inv_std[i])) {
                return MC_V0_ERROR_DECISION;
            }
        }
    }

    int has_quantized_aux =
        (model->aux_count > 0u && model->spatial_layer_count < model->layer_count);
    if (has_quantized_aux) {
        if (model->spatial_layer_count == 0u) {
            return MC_V0_ERROR_ARGUMENT;
        }
        if (!finite_positive_f32(model->aux_scale)) {
            return MC_V0_ERROR_DECISION;
        }
    }

    size_t cur_elems = (size_t)model->grid_count;
    size_t max_elems = cur_elems;
    float cur_scale = model->input_scale;
    int8_t cur_zp = model->input_zero_point;

    for (size_t i = 0u; i < (size_t)model->layer_count; ++i) {
        const mc_nn_layer_desc *layer = &model->layers[i];
        size_t out_elems = 0u;
        mc_v0_result res =
            validate_layer(layer, cur_elems, cur_scale, cur_zp, &out_elems);
        if (res != MC_NN_OK) {
            return res;
        }
        cur_elems = out_elems;
        cur_scale = layer->out_scale;
        cur_zp = layer->out_zero_point;
        if (cur_elems > max_elems) {
            max_elems = cur_elems;
        }
        if (has_quantized_aux && i + 1u == (size_t)model->spatial_layer_count) {
            if (layer->out_scale != model->aux_scale ||
                layer->out_zero_point != model->aux_zero_point) {
                return MC_V0_ERROR_ARGUMENT;
            }
            cur_elems += (size_t)model->aux_count;
            if (cur_elems > MC_NN_MAX_TENSOR_ELEMS) {
                return MC_V0_ERROR_ARGUMENT;
            }
            if (cur_elems > max_elems) {
                max_elems = cur_elems;
            }
        }
    }

    if (cur_scale != model->feature_scale || cur_zp != model->feature_zero_point) {
        return MC_V0_ERROR_ARGUMENT;
    }
    size_t expected_features =
        cur_elems +
        ((model->aux_count > 0u && model->spatial_layer_count == model->layer_count)
             ? (size_t)model->aux_count
             : 0u);
    if (expected_features != (size_t)model->feature_count) {
        return MC_V0_ERROR_ARGUMENT;
    }
    if ((model->required_arena_bytes & 1u) != 0u ||
        model->required_arena_bytes < 2u * max_elems) {
        return MC_V0_ERROR_LENGTH;
    }

    for (size_t h = 0u; h < (size_t)model->head_count; ++h) {
        const mc_nn_head_desc *head = &model->heads[h];
        if (head->question_id == 0u || head->option_count < 2u ||
            head->option_count > MC_V0_HEAD_MAX_OUTPUTS || head->weights == NULL ||
            head->biases == NULL) {
            return MC_V0_ERROR_ARGUMENT;
        }
        if (head->answer_type != (uint8_t)MC_V0_TYPE_NOUL &&
            head->answer_type != (uint8_t)MC_V0_TYPE_CHOICE &&
            head->answer_type != (uint8_t)MC_V0_TYPE_SCORE) {
            return MC_V0_ERROR_ARGUMENT;
        }
        if (head->answer_type == (uint8_t)MC_V0_TYPE_NOUL && head->option_count != 2u) {
            return MC_V0_ERROR_ARGUMENT;
        }
        for (size_t prev = 0u; prev < h; ++prev) {
            if (model->heads[prev].question_id == head->question_id) {
                return MC_V0_ERROR_ARGUMENT;
            }
        }
        size_t rows = (head->answer_type == (uint8_t)MC_V0_TYPE_NOUL)
                          ? 1u
                          : (size_t)head->option_count;
        if (head->weight_count != rows * (size_t)model->feature_count ||
            head->bias_count != rows) {
            return MC_V0_ERROR_LENGTH;
        }
        for (size_t idx = 0u; idx < head->weight_count; ++idx) {
            if (!isfinite(head->weights[idx])) {
                return MC_V0_ERROR_DECISION;
            }
        }
        for (size_t idx = 0u; idx < head->bias_count; ++idx) {
            if (!isfinite(head->biases[idx])) {
                return MC_V0_ERROR_DECISION;
            }
        }
    }

    return MC_NN_OK;
}

static MC_NN_NOINLINE void run_conv2d(const mc_nn_layer_desc *layer, const int8_t *src,
                                      int8_t *dst) {
    size_t in_per_group = (size_t)layer->in_c / (size_t)layer->groups;
    size_t out_per_group = (size_t)layer->out_c / (size_t)layer->groups;
    int32_t in_zp = (int32_t)layer->in_zero_point;
    int32_t out_zp = (int32_t)layer->out_zero_point;
    int32_t q_min =
        (layer->activation == (uint8_t)MC_NN_ACT_RELU) ? out_zp : (int32_t)(-128);

    for (size_t oc = 0u; oc < (size_t)layer->out_c; ++oc) {
        size_t group_idx = oc / out_per_group;
        size_t ic_base = group_idx * in_per_group;
        int32_t bias_oc = layer->biases[oc];
        double mult_oc = (double)layer->out_multipliers[oc];
        const int8_t *w_oc =
            layer->weights + oc * in_per_group * (size_t)layer->k_h * (size_t)layer->k_w;

        for (size_t oh = 0u; oh < (size_t)layer->out_h; ++oh) {
            int32_t ih_origin = (int32_t)(oh * (size_t)layer->stride_h) -
                                (int32_t)layer->pad_h;
            for (size_t ow = 0u; ow < (size_t)layer->out_w; ++ow) {
                int32_t iw_origin = (int32_t)(ow * (size_t)layer->stride_w) -
                                    (int32_t)layer->pad_w;
                int32_t acc = bias_oc;
                for (size_t ic_rel = 0u; ic_rel < in_per_group; ++ic_rel) {
                    size_t ic = ic_base + ic_rel;
                    const int8_t *src_c =
                        src + ic * (size_t)layer->in_h * (size_t)layer->in_w;
                    const int8_t *w_c =
                        w_oc + ic_rel * (size_t)layer->k_h * (size_t)layer->k_w;
                    for (uint8_t kh = 0u; kh < layer->k_h; ++kh) {
                        int32_t ih = ih_origin + (int32_t)kh;
                        if (ih < 0 || ih >= (int32_t)layer->in_h) {
                            continue;
                        }
                        const int8_t *src_row = src_c + (size_t)ih * (size_t)layer->in_w;
                        const int8_t *w_row = w_c + (size_t)kh * (size_t)layer->k_w;
                        for (uint8_t kw = 0u; kw < layer->k_w; ++kw) {
                            int32_t iw = iw_origin + (int32_t)kw;
                            if (iw < 0 || iw >= (int32_t)layer->in_w) {
                                continue;
                            }
                            acc += ((int32_t)src_row[(size_t)iw] - in_zp) *
                                   (int32_t)w_row[(size_t)kw];
                        }
                    }
                }
                double y_q = rint((double)acc * mult_oc) + (double)out_zp;
                dst[(oc * (size_t)layer->out_h + oh) * (size_t)layer->out_w + ow] =
                    clamp_q_i8(y_q, q_min);
            }
        }
    }
}

static MC_NN_NOINLINE void run_avgpool2d(const mc_nn_layer_desc *layer, const int8_t *src,
                                         int8_t *dst) {
    int32_t in_zp = (int32_t)layer->in_zero_point;
    int32_t out_zp = (int32_t)layer->out_zero_point;
    double window_n = (double)((uint32_t)layer->k_h * (uint32_t)layer->k_w);
    double ratio = (double)layer->in_scale / (double)layer->out_scale;

    for (size_t ch = 0u; ch < (size_t)layer->out_c; ++ch) {
        const int8_t *src_c = src + ch * (size_t)layer->in_h * (size_t)layer->in_w;
        int8_t *dst_c = dst + ch * (size_t)layer->out_h * (size_t)layer->out_w;
        for (size_t oh = 0u; oh < (size_t)layer->out_h; ++oh) {
            size_t ih_base = oh * (size_t)layer->stride_h;
            for (size_t ow = 0u; ow < (size_t)layer->out_w; ++ow) {
                size_t iw_base = ow * (size_t)layer->stride_w;
                int32_t acc = 0;
                for (uint8_t kh = 0u; kh < layer->k_h; ++kh) {
                    const int8_t *src_row =
                        src_c + (ih_base + (size_t)kh) * (size_t)layer->in_w;
                    for (uint8_t kw = 0u; kw < layer->k_w; ++kw) {
                        acc += (int32_t)src_row[iw_base + (size_t)kw] - in_zp;
                    }
                }
                double scaled = ((double)acc / window_n) * ratio;
                double y_q = rint(scaled) + (double)out_zp;
                dst_c[oh * (size_t)layer->out_w + ow] = clamp_q_i8(y_q, -128);
            }
        }
    }
}

static MC_NN_NOINLINE void run_linear(const mc_nn_layer_desc *layer, const int8_t *src,
                                      int8_t *dst) {
    size_t in_elems = (size_t)layer->in_c;
    int32_t in_zp = (int32_t)layer->in_zero_point;
    int32_t out_zp = (int32_t)layer->out_zero_point;
    int32_t q_min =
        (layer->activation == (uint8_t)MC_NN_ACT_RELU) ? out_zp : (int32_t)(-128);

    for (size_t oc = 0u; oc < (size_t)layer->out_c; ++oc) {
        int32_t acc = layer->biases[oc];
        const int8_t *w_row = layer->weights + oc * in_elems;
        for (size_t ic = 0u; ic < in_elems; ++ic) {
            acc += ((int32_t)src[ic] - in_zp) * (int32_t)w_row[ic];
        }
        double y_q = rint((double)acc * (double)layer->out_multipliers[oc]) +
                     (double)out_zp;
        dst[oc] = clamp_q_i8(y_q, q_min);
    }
}

static float normalized_input_at(const mc_nn_model_desc *model, const float *inputs,
                                 size_t index) {
    if (model->input_mean != NULL) {
        return (inputs[index] - model->input_mean[index]) * model->input_inv_std[index];
    }
    return inputs[index];
}

mc_v0_result mc_nn_trunk_cpu(const void *trunk_ctx, const float *inputs,
                             size_t input_count, mc_nn_workspace *ws,
                             float *features_out, size_t feature_cap) {
    if (trunk_ctx == NULL || inputs == NULL || ws == NULL || ws->arena == NULL ||
        features_out == NULL) {
        return MC_V0_ERROR_ARGUMENT;
    }
    const mc_nn_model_desc *model = (const mc_nn_model_desc *)trunk_ctx;
    mc_v0_result valid = mc_nn_validate_model(model);
    if (valid != MC_NN_OK) {
        return valid;
    }
    if (input_count != (size_t)model->input_count) {
        return MC_V0_ERROR_ARGUMENT;
    }
    if (ws->arena_bytes < model->required_arena_bytes ||
        feature_cap < (size_t)model->feature_count) {
        return MC_V0_ERROR_LENGTH;
    }

    for (size_t i = 0u; i < input_count; ++i) {
        if (!isfinite(inputs[i])) {
            return MC_V0_ERROR_DECISION;
        }
        float v = normalized_input_at(model, inputs, i);
        if (!isfinite(v)) {
            return MC_V0_ERROR_DECISION;
        }
    }

    size_t half = model->required_arena_bytes / 2u;
    int8_t *bufs[2] = {ws->arena, ws->arena + half};
    size_t cur_buf = 0u;

    for (size_t i = 0u; i < (size_t)model->grid_count; ++i) {
        float v = normalized_input_at(model, inputs, i);
        bufs[0][i] = quantize_f32_i8(v, model->input_scale, model->input_zero_point);
    }

    int has_quantized_aux =
        (model->aux_count > 0u && model->spatial_layer_count < model->layer_count);
    size_t cur_elems = (size_t)model->grid_count;

    for (size_t i = 0u; i < (size_t)model->layer_count; ++i) {
        const mc_nn_layer_desc *layer = &model->layers[i];
        const int8_t *src = bufs[cur_buf];
        int8_t *dst = bufs[cur_buf ^ 1u];

        if (layer->op == (uint8_t)MC_NN_OP_CONV2D) {
            run_conv2d(layer, src, dst);
        } else if (layer->op == (uint8_t)MC_NN_OP_AVGPOOL2D) {
            run_avgpool2d(layer, src, dst);
        } else {
            run_linear(layer, src, dst);
        }

        cur_buf ^= 1u;
        cur_elems = (size_t)layer->out_c * (size_t)layer->out_h * (size_t)layer->out_w;

        if (has_quantized_aux && i + 1u == (size_t)model->spatial_layer_count) {
            for (size_t a = 0u; a < (size_t)model->aux_count; ++a) {
                float v = normalized_input_at(model, inputs, (size_t)model->grid_count + a);
                bufs[cur_buf][cur_elems + a] =
                    quantize_f32_i8(v, model->aux_scale, model->aux_zero_point);
            }
            cur_elems += (size_t)model->aux_count;
        }
    }

    const int8_t *final_q = bufs[cur_buf];
    for (size_t i = 0u; i < cur_elems; ++i) {
        double deq = ((double)((int32_t)final_q[i] - (int32_t)model->feature_zero_point)) *
                     (double)model->feature_scale;
        features_out[i] = (float)deq;
    }

    if (model->aux_count > 0u && model->spatial_layer_count == model->layer_count) {
        for (size_t a = 0u; a < (size_t)model->aux_count; ++a) {
            features_out[cur_elems + a] =
                normalized_input_at(model, inputs, (size_t)model->grid_count + a);
        }
    }

    return MC_NN_OK;
}

static mc_v0_result nn_softmax_generic(const float *logits, size_t option_count,
                                       float *probabilities) {
    if (option_count == 2u || option_count == 4u || option_count == 5u) {
        return mc_v0_softmax(logits, option_count, probabilities, option_count);
    }
    if (option_count != 3u) {
        return MC_V0_ERROR_ARGUMENT;
    }
    double maximum = logits[0];
    for (size_t i = 0u; i < 3u; ++i) {
        if (!isfinite(logits[i])) {
            return MC_V0_ERROR_DECISION;
        }
        if ((double)logits[i] > maximum) {
            maximum = (double)logits[i];
        }
    }
    double weights[3];
    double total = 0.0;
    for (size_t i = 0u; i < 3u; ++i) {
        weights[i] = exp((double)logits[i] - maximum);
        total += weights[i];
    }
    for (size_t i = 0u; i < 3u; ++i) {
        probabilities[i] = (float)(weights[i] / total);
    }
    return MC_V0_MATH_OK;
}

static mc_v0_result nn_compute_confidence(const mc_v0_answer *answer, double *confidence) {
    if (mc_v0_answer_confidence(answer, confidence) == MC_V0_MATH_OK) {
        return MC_V0_MATH_OK;
    }
    if (answer->option_count < 2u || answer->option_count > MC_V0_HEAD_MAX_OUTPUTS ||
        answer->selected >= answer->option_count) {
        return MC_V0_ERROR_DECISION;
    }
    double total = 0.0;
    size_t mode = 0u;
    for (size_t i = 0u; i < (size_t)answer->option_count; ++i) {
        float p = answer->probabilities[i];
        if (!isfinite(p) || p < 0.0f || p > 1.0f) {
            return MC_V0_ERROR_DECISION;
        }
        total += (double)p;
        if (p > answer->probabilities[mode]) {
            mode = i;
        }
    }
    if (fabs(total - 1.0) > 1e-6) {
        return MC_V0_ERROR_DECISION;
    }
    double expected = -1.0;
    if (answer->answer_type == (uint8_t)MC_V0_TYPE_CHOICE) {
        double uniform = 1.0 / (double)answer->option_count;
        expected = ((double)answer->probabilities[mode] - uniform) / (1.0 - uniform);
    } else if (answer->answer_type == (uint8_t)MC_V0_TYPE_SCORE) {
        double deviation = 0.0;
        double uniform = 0.0;
        for (size_t i = 0u; i < (size_t)answer->option_count; ++i) {
            double dist = fabs((double)i - (double)mode);
            deviation += (double)answer->probabilities[i] * dist;
            uniform += dist;
        }
        expected = 1.0 - deviation / (uniform / (double)answer->option_count);
    }
    if (answer->answer_type != (uint8_t)MC_V0_TYPE_NOUL && expected < 0.0) {
        expected = 0.0;
    }
    *confidence = expected;
    return MC_V0_MATH_OK;
}

mc_v0_result mc_nn_infer(const mc_nn_model_desc *model, mc_nn_trunk_fn trunk_fn,
                         const void *trunk_ctx, const float *inputs,
                         size_t input_count, mc_nn_workspace *ws,
                         mc_v0_answer *answers_out, size_t answer_cap) {
    if (model == NULL || inputs == NULL || ws == NULL || ws->features == NULL ||
        answers_out == NULL) {
        return MC_V0_ERROR_ARGUMENT;
    }
    mc_v0_result valid = mc_nn_validate_model(model);
    if (valid != MC_NN_OK) {
        return valid;
    }
    if (input_count != (size_t)model->input_count) {
        return MC_V0_ERROR_ARGUMENT;
    }
    if (ws->feature_cap < (size_t)model->feature_count ||
        answer_cap < (size_t)model->head_count) {
        return MC_V0_ERROR_LENGTH;
    }
    for (size_t i = 0u; i < input_count; ++i) {
        if (!isfinite(inputs[i])) {
            return MC_V0_ERROR_DECISION;
        }
    }

    mc_nn_trunk_fn effective_fn = (trunk_fn != NULL) ? trunk_fn : mc_nn_trunk_cpu;
    const void *effective_ctx = (trunk_ctx != NULL) ? trunk_ctx : (const void *)model;

    mc_v0_result res = effective_fn(effective_ctx, inputs, input_count, ws,
                                    ws->features, ws->feature_cap);
    if (res != MC_NN_OK) {
        return res;
    }

    for (size_t i = 0u; i < (size_t)model->feature_count; ++i) {
        if (!isfinite(ws->features[i])) {
            return MC_V0_ERROR_DECISION;
        }
    }

    mc_v0_answer staged[MC_NN_MAX_HEADS];
    for (size_t h = 0u; h < (size_t)model->head_count; ++h) {
        const mc_nn_head_desc *head = &model->heads[h];
        mc_v0_answer *ans = &staged[h];
        memset(ans, 0, sizeof(*ans));
        ans->question_id = head->question_id;
        ans->answer_type = head->answer_type;
        ans->option_count = head->option_count;

        size_t rows = (head->answer_type == (uint8_t)MC_V0_TYPE_NOUL)
                          ? 1u
                          : (size_t)head->option_count;
        float logits[MC_V0_HEAD_MAX_OUTPUTS];
        res = mc_v0_dense_head(ws->features, (size_t)model->feature_count,
                               head->weights, head->weight_count,
                               head->biases, head->bias_count,
                               rows, logits, MC_V0_HEAD_MAX_OUTPUTS);
        if (res != MC_V0_HEAD_OK) {
            return res;
        }

        if (head->answer_type == (uint8_t)MC_V0_TYPE_NOUL) {
            res = mc_v0_sigmoid(logits[0], ans->probabilities, 2u);
        } else {
            res = nn_softmax_generic(logits, (size_t)head->option_count,
                                     ans->probabilities);
        }
        if (res != MC_V0_MATH_OK) {
            return res;
        }

        uint8_t best = 0u;
        for (uint8_t opt = 1u; opt < head->option_count; ++opt) {
            if (ans->probabilities[opt] > ans->probabilities[best]) {
                best = opt;
            }
        }
        ans->selected = best;

        double conf = 0.0;
        res = nn_compute_confidence(ans, &conf);
        if (res != MC_V0_MATH_OK) {
            return res;
        }
        ans->confidence = (float)conf;
    }

    memcpy(answers_out, staged, (size_t)model->head_count * sizeof(staged[0]));
    return MC_NN_OK;
}
