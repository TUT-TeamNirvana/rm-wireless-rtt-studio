#ifndef RM_RTT_LINK_H
#define RM_RTT_LINK_H
#ifdef __cplusplus
extern "C" {
#endif
#include "rm_rtt_protocol.h"

/* Write returns n for success or 0 for backpressure. Read never blocks. */
typedef struct {
    void *user;
    size_t (*read)(void *user, uint8_t *bytes, size_t n);
    size_t (*write)(void *user, const uint8_t *bytes, size_t n);
} rm_rtt_io_t;

typedef struct {
    uint8_t bytes[RM_RTT_BOOT_CAPACITY];
    size_t head, used;
    uint32_t dropped_count;
} rm_rtt_bootbuf_t;

typedef struct {
    uint8_t *rx, *tx;
    size_t rx_used, tx_used, tx_capacity;
} rm_rtt_memory_io_t;

typedef struct { unsigned channel; } rm_rtt_segger_io_t;
/* 角度对按电机注册顺序排列。无目标时保留原始反馈。 */
typedef enum {
    RM_ANGLE_INACTIVE, RM_ANGLE_JOINT, RM_ANGLE_IMU, RM_ANGLE_WORLD
} rm_angle_source_t;

typedef struct {
    rm_angle_source_t source;
    float target_rad, feedback_rad;
} rm_rtt_angle_t;

typedef struct {
    rm_rtt_io_t io;
    const rm_rtt_angle_t *angles;
    rm_rtt_bootbuf_t boot;
    rm_rtt_decoder_t decoder;
    rm_rtt_frame_t incoming, outgoing;
    uint8_t wire[RM_RTT_MAX_WIRE];
    rm_rtt_motor_desc_t motors[RM_RTT_MAX_MOTORS];
    rm_rtt_param_desc_t params[RM_RTT_MAX_PARAMS];
    const rm_rtt_referee_sample_t *referee;
    const rm_rtt_shooter_sample_t *shooter;
    const rm_rtt_supcap_sample_t *supcap;
    char vehicle[RM_RTT_TEXT_MAX + 1u];
    uint32_t seq;
    uint32_t sub_motor_mask;
    uint16_t boot_id, cap_stream_mask, sub_stream_mask;
    uint8_t board_role;
    uint8_t motor_count, param_count, requested, announced;
} rm_rtt_t;

rm_rtt_io_t rm_rtt_memory_io(rm_rtt_memory_io_t *memory);
/* Requires SEGGER RTT sources and RM_RTT_USE_SEGGER at compile time. */
rm_rtt_io_t rm_rtt_segger_io(rm_rtt_segger_io_t *adapter);

/* One control-loop owner. Register before the first poll. Use static storage. */
void rm_rtt_early_init(rm_rtt_t *ctx, uint16_t boot_id, rm_rtt_io_t io_ops);
int rm_rtt_set_vehicle(rm_rtt_t *ctx, const char *name);
int rm_rtt_set_board_role(rm_rtt_t *ctx, rm_rtt_board_role_t role);
int rm_rtt_register_motor(rm_rtt_t *ctx, const char *name, const char *group,
                         rm_rtt_motor_type_t model, uint16_t bus_id,
                         const rm_rtt_motor_sample_t *sample);
int rm_rtt_register_referee(rm_rtt_t *ctx, const rm_rtt_referee_sample_t *sample);
int rm_rtt_register_shooter(rm_rtt_t *ctx, const rm_rtt_shooter_sample_t *sample);
int rm_rtt_register_supcap(rm_rtt_t *ctx, const rm_rtt_supcap_sample_t *sample);
int rm_rtt_register_param_f32(rm_rtt_t *ctx, uint16_t id, const char *name,
                             const char *unit, const float *value, float min_v, float max_v);
void rm_rtt_log(rm_rtt_t *ctx, uint32_t now_ms, rm_rtt_level_t level,
                const char *tag, const char *message);
void rm_rtt_publish_telemetry(rm_rtt_t *ctx, uint32_t now_ms,
                              const rm_rtt_health_sample_t *health);
void rm_rtt_poll(rm_rtt_t *ctx, uint32_t now_ms);
/* SDK internals shared by the translation units. */
int rm_rtt_boot_push(rm_rtt_bootbuf_t *buf, const uint8_t *wire, size_t n);
int rm_rtt_boot_flush_one(rm_rtt_bootbuf_t *buf, const rm_rtt_io_t *io,
                           uint8_t *scratch);
#ifdef __cplusplus
}
#endif
#endif
