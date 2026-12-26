#ifndef RM_RTT_PROTOCOL_H
#define RM_RTT_PROTOCOL_H

#include <stddef.h>
#include <stdint.h>

#define RM_RTT_VERSION 1u
#define RM_RTT_HEADER_SIZE 14u
#define RM_RTT_MAX_PAYLOAD 2048u
#define RM_RTT_MAX_RAW (RM_RTT_HEADER_SIZE + RM_RTT_MAX_PAYLOAD + 2u)
#define RM_RTT_MAX_WIRE (RM_RTT_MAX_RAW + RM_RTT_MAX_RAW / 254u + 2u)
#define RM_RTT_TEXT_MAX 31u
#define RM_RTT_MAX_MOTORS 24u
#define RM_RTT_MAX_PARAMS 24u
#define RM_RTT_BOOT_CAPACITY 16384u
#define RM_RTT_HEARTBEAT_TIMEOUT_MS 200u
#define RM_RTT_SWEEP_STATIC_MS 6000u
#define RM_RTT_SWEEP_DURATION_MS 15000u
#define RM_RTT_SYSID_BATCH 12u

typedef enum {
    MSG_MANIFEST = 1, MSG_LOG, MSG_MOTOR_BATCH, MSG_REFEREE, MSG_HEALTH,
    MSG_PARAM_SNAPSHOT, MSG_SYSID_CHUNK, MSG_ACK,
    MSG_SHOOTER = 9, MSG_SUPCAP = 10,
    MSG_CMD_GET_MANIFEST = 0x81, MSG_CMD_SET_PARAM, MSG_CMD_RESET_PARAMS,
    MSG_CMD_SWEEP_START, MSG_CMD_SWEEP_STOP, MSG_CMD_HEARTBEAT,
    MSG_CMD_SET_SUBSCRIPTION = 0x87
} rm_rtt_msg_t;

typedef enum {
    RM_RTT_BOARD_UNKNOWN = 0,
    RM_RTT_BOARD_GIMBAL = 1,
    RM_RTT_BOARD_CHASSIS = 2,
    RM_RTT_BOARD_FULL = 3
} rm_rtt_board_role_t;

#define RM_RTT_STREAM_MOTORS  (1u << 0)
#define RM_RTT_STREAM_ANGLES  (1u << 1)
#define RM_RTT_STREAM_REFEREE (1u << 2)
#define RM_RTT_STREAM_SHOOTER (1u << 3)
#define RM_RTT_STREAM_SUPCAP  (1u << 4)
#define RM_RTT_STREAM_HEALTH  (1u << 5)
#define RM_RTT_STREAM_LOGS    (1u << 6)
#define RM_RTT_STREAM_ALL     0x007Fu

typedef enum {
    RM_RTT_DEBUG, RM_RTT_INFO, RM_RTT_WARN, RM_RTT_ERROR
} rm_rtt_level_t;

typedef enum {
    RM_RTT_OK, RM_RTT_INVALID, RM_RTT_NOT_FOUND, RM_RTT_BUSY,
    RM_RTT_UNAVAILABLE, RM_RTT_ABORTED
} rm_rtt_status_t;

typedef enum {
    RM_RTT_CUSTOM, RM_RTT_M3508, RM_RTT_GM6020, RM_RTT_M2006, RM_RTT_DM4310
} rm_rtt_motor_type_t;

typedef struct {
    uint8_t version, msg_type;
    uint16_t boot_id;
    uint32_t seq, mcu_ms;
    uint16_t payload_len;
    uint8_t payload[RM_RTT_MAX_PAYLOAD];
} rm_rtt_frame_t;

typedef struct {
    uint8_t wire[RM_RTT_MAX_WIRE];
    uint8_t raw[RM_RTT_MAX_RAW];
    size_t used;
    uint32_t rejected;
    uint8_t discarding;
} rm_rtt_decoder_t;

typedef struct {
    float theta_rad, omega_rad_s, tau_desired_nm, tau_actual_nm, temp_c;
    uint32_t fault_code;
    uint8_t online;
} rm_rtt_motor_sample_t;

typedef struct {
    uint16_t hp, max_hp;
    float power_w, power_limit_w, buffer_j, heat;
    uint8_t online;
} rm_rtt_referee_sample_t;

typedef struct {
    float cpu_pct;
    uint32_t can_error_count;
} rm_rtt_health_sample_t;

typedef struct {
    float fric_left_ref, fric_left_fdb;
    float fric_right_ref, fric_right_fdb;
    float trigger_speed, trigger_current;
    uint16_t heat, heat_limit;
    uint32_t jam_count;
    uint8_t enabled, armed, fric_at_speed, heat_allowed;
    uint8_t mode, jam_state, fault;
} rm_rtt_shooter_sample_t;

typedef struct {
    float cap_energy_pct, chassis_power_w, power_limit_w;
    float referee_limit_w, final_limit_w, energy_buffer_j;
    uint8_t online, output_disabled, using_cap, boost_enabled;
    uint8_t state, status_flags;
} rm_rtt_supcap_sample_t;

typedef struct {
    uint32_t t_ms;
    float theta_ref, theta_imu, omega_imu, theta_enc, omega_enc, tau_cmd;
} rm_rtt_sysid_sample_t;

typedef struct {
    char name[RM_RTT_TEXT_MAX + 1u], group[RM_RTT_TEXT_MAX + 1u];
    uint16_t bus_id;
    uint8_t model;
    const rm_rtt_motor_sample_t *sample;
} rm_rtt_motor_desc_t;

typedef struct {
    char name[RM_RTT_TEXT_MAX + 1u], unit[RM_RTT_TEXT_MAX + 1u];
    uint16_t id;
    float min_v, max_v, baseline_value;
    float *value;
} rm_rtt_param_desc_t;

uint16_t rm_rtt_crc16(const uint8_t *bytes, size_t n);
uint16_t rm_rtt_get_u16(const uint8_t *bytes);
uint32_t rm_rtt_get_u32(const uint8_t *bytes);
float rm_rtt_get_f32(const uint8_t *bytes);
void rm_rtt_put_u16(uint8_t *bytes, uint16_t value);
void rm_rtt_put_u32(uint8_t *bytes, uint32_t value);
void rm_rtt_put_f32(uint8_t *bytes, float value);
size_t rm_rtt_frame_encode(const rm_rtt_frame_t *frame, uint8_t *wire,
                           size_t capacity);
int rm_rtt_decoder_feed(rm_rtt_decoder_t *decoder, uint8_t byte,
                        rm_rtt_frame_t *frame);

#endif
