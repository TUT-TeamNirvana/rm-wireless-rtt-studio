#ifndef RM_TUNING_H
#define RM_TUNING_H
#include "rm_rtt_link.h"
#ifdef __cplusplus
extern "C" {
#endif
#define RM_RTT_HEARTBEAT_TIMEOUT_MS 200u
#define RM_RTT_SWEEP_STATIC_MS 6000u
#define RM_RTT_SWEEP_DURATION_MS 15000u
#define RM_RTT_SYSID_BATCH 12u

enum {
    MSG_SYSID_CHUNK = 7, MSG_CMD_SET_PARAM = 0x82, MSG_CMD_RESET_PARAMS,
    MSG_CMD_SWEEP_START, MSG_CMD_SWEEP_STOP, MSG_CMD_HEARTBEAT
};

typedef struct {
    uint32_t t_ms;
    float theta_ref, theta_imu, omega_imu, theta_enc, omega_enc, tau_cmd;
} rm_rtt_sysid_sample_t;

typedef void (*rm_rtt_torque_hook_t)(void *user, float tau_nm);

typedef struct {
    rm_rtt_t link;
    float *writable[RM_RTT_MAX_PARAMS];
    uint32_t last_heartbeat_ms, sweep_start_ms, sample_count;
    uint8_t heartbeat_seen, sweep_active, chunk_count;
    const float *sweep_theta_rad;
    rm_rtt_torque_hook_t torque_hook;
    void *torque_user;
    float theta_min, theta_max, torque_limit_nm, amplitude_nm;
    uint8_t chunk[1u + 28u * RM_RTT_SYSID_BATCH];
} rm_tuning_t;

void rm_tuning_early_init(rm_tuning_t *ctx, uint16_t id, rm_rtt_io_t io);
void rm_tuning_poll(rm_tuning_t *ctx, uint32_t now);
int rm_tuning_register_param_f32(rm_tuning_t *ctx, uint16_t id, const char *name,
                                 const char *unit, float *value, float lo, float hi);
int rm_rtt_bind_sweep_axis(rm_tuning_t *ctx, const float *theta_enc_rad,
                          float theta_min, float theta_max, float torque_limit_nm,
                          rm_rtt_torque_hook_t hook, void *user);
int rm_rtt_step_sweep(rm_tuning_t *ctx, uint32_t now_ms, float theta_enc_rad,
                      float *tau_out_nm);
/* Valid while active. Host captures end-of-tick values via rm_rtt_record_sysid. */
float rm_rtt_sweep_reference_rad(const rm_tuning_t *ctx, uint32_t now_ms);
int rm_rtt_record_sysid(rm_tuning_t *ctx, const rm_rtt_sysid_sample_t *sample);

#ifdef __cplusplus
}
#endif
#endif
