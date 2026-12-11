#ifndef MICRO_CLASSIFIER_NN_H
#define MICRO_CLASSIFIER_NN_H

#include <stddef.h>
#include <stdint.h>

#include "micro_classifier_heads.h"

#define MC_NN_ABI_VERSION UINT16_C(1)
#define MC_NN_MAX_LAYERS UINT32_C(16)
#define MC_NN_MAX_HEADS UINT32_C(8)
#define MC_NN_MAX_FEATURES MC_V0_HEAD_MAX_FEATURES
#define MC_NN_MAX_TENSOR_ELEMS UINT32_C(4096)
#define MC_NN_OK MC_V0_DECODE_OK

typedef enum {
    MC_NN_OP_CONV2D = 1,
    MC_NN_OP_AVGPOOL2D = 2,
    MC_NN_OP_LINEAR = 3
} mc_nn_op_t;

typedef enum {
    MC_NN_ACT_NONE = 0,
    MC_NN_ACT_RELU = 1
} mc_nn_act_t;

typedef struct {
    uint8_t op;
    uint8_t activation;
    uint16_t in_c;
    uint16_t in_h;
    uint16_t in_w;
    uint16_t out_c;
    uint16_t out_h;
    uint16_t out_w;
    uint8_t k_h;
    uint8_t k_w;
    uint8_t stride_h;
    uint8_t stride_w;
    uint8_t pad_h;
    uint8_t pad_w;
    uint8_t groups;
    int8_t in_zero_point;
    int8_t out_zero_point;
    float in_scale;
    float out_scale;
    const int8_t *weights;
    size_t weight_count;
    const int32_t *biases;
    size_t bias_count;
    const float *out_multipliers;
    size_t multiplier_count;
} mc_nn_layer_desc;

typedef struct {
    uint8_t question_id;
    uint8_t answer_type;
    uint8_t option_count;
    uint8_t _pad;
    const float *weights;
    size_t weight_count;
    const float *biases;
    size_t bias_count;
} mc_nn_head_desc;

typedef struct {
    uint16_t abi_version;
    uint16_t model_version;
    uint16_t catalogue_version;
    uint16_t input_count;
    uint16_t grid_count;
    uint16_t aux_count;
    uint16_t feature_count;
    uint16_t layer_count;
    uint16_t spatial_layer_count;
    uint16_t head_count;
    int8_t input_zero_point;
    int8_t aux_zero_point;
    int8_t feature_zero_point;
    uint8_t _pad;
    float input_scale;
    float aux_scale;
    float feature_scale;
    const float *input_mean;
    const float *input_inv_std;
    const mc_nn_layer_desc *layers;
    const mc_nn_head_desc *heads;
    size_t required_arena_bytes;
} mc_nn_model_desc;

typedef struct {
    int8_t *arena;
    size_t arena_bytes;
    float *features;
    size_t feature_cap;
} mc_nn_workspace;

typedef mc_v0_result (*mc_nn_trunk_fn)(const void *trunk_ctx, const float *inputs,
                                       size_t input_count, mc_nn_workspace *ws,
                                       float *features_out, size_t feature_cap);

mc_v0_result mc_nn_validate_model(const mc_nn_model_desc *model);

mc_v0_result mc_nn_trunk_cpu(const void *trunk_ctx, const float *inputs,
                             size_t input_count, mc_nn_workspace *ws,
                             float *features_out, size_t feature_cap);

mc_v0_result mc_nn_infer(const mc_nn_model_desc *model, mc_nn_trunk_fn trunk_fn,
                         const void *trunk_ctx, const float *inputs,
                         size_t input_count, mc_nn_workspace *ws,
                         mc_v0_answer *answers_out, size_t answer_cap);

#endif
