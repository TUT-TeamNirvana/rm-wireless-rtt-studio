#include "rm_rtt_link.h"
#include <math.h>
#include <string.h>

static int copy_text(char *dst, const char *src, int allow_empty)
{
    size_t n;
    if (!src) return 0;
    n = strlen(src);
    if (n > RM_RTT_TEXT_MAX || (!allow_empty && !n)) return 0;
    memcpy(dst, src, n + 1u);
    return 1;
}

static uint8_t *text(uint8_t *p, const char *s, size_t max)
{
    size_t n = 0;
    while (n < max && s[n]) ++n;
    *p++ = (uint8_t)n;
    memcpy(p, s, n);
    return p + n;
}

static uint8_t *floats(uint8_t *p, const float *values, size_t n)
{
    size_t i;
    for (i = 0; i < n; ++i) rm_rtt_put_f32(p + 4u * i, values[i]);
    return p + 4u * n;
}

static int emit(rm_rtt_t *c, uint8_t type, uint32_t now, size_t len)
{
    size_t n;
    rm_rtt_frame_t *f = &c->outgoing;
    f->version = RM_RTT_VERSION;
    f->msg_type = type;
    f->boot_id = c->boot_id;
    f->seq = ++c->seq;
    f->mcu_ms = now;
    f->payload_len = (uint16_t)len;
    n = rm_rtt_frame_encode(f, c->wire, sizeof(c->wire));
    if (!n) return 0;
    if (c->requested && !c->boot.used && c->io.write &&
        c->io.write(c->io.user, c->wire, n) == n) return 1;
    return rm_rtt_boot_push(&c->boot, c->wire, n);
}

void rm_rtt_early_init(rm_rtt_t *c, uint16_t id, rm_rtt_io_t io)
{
    memset(c, 0, sizeof(*c));
    c->boot_id = id;
    c->io = io;
    c->board_role = (uint8_t)RM_RTT_BOARD_FULL;
    c->cap_stream_mask = RM_RTT_STREAM_HEALTH | RM_RTT_STREAM_LOGS;
    c->sub_stream_mask = RM_RTT_STREAM_ALL;
    c->sub_motor_mask = 0x00FFFFFFu;
    memcpy(c->vehicle, "RoboMaster", sizeof("RoboMaster"));
}

int rm_rtt_set_vehicle(rm_rtt_t *c, const char *name)
{
    return !c->requested && copy_text(c->vehicle, name, 0);
}

int rm_rtt_set_board_role(rm_rtt_t *c, rm_rtt_board_role_t role)
{
    if (c->requested || (unsigned)role > RM_RTT_BOARD_FULL) return 0;
    c->board_role = (uint8_t)role;
    return 1;
}

/* Reserve space for the maximum vehicle name, ext caps header, and sweep descriptor. */
static size_t manifest_size(const rm_rtt_t *c)
{
    size_t i, n = 61u;
    for (i = 0; i < c->motor_count; ++i)
        n += 5u + strlen(c->motors[i].name) + strlen(c->motors[i].group);
    for (i = 0; i < c->param_count; ++i)
        n += 16u + strlen(c->params[i].name) + strlen(c->params[i].unit);
    return n;
}

int rm_rtt_register_motor(rm_rtt_t *c, const char *name, const char *group,
                          rm_rtt_motor_type_t model, uint16_t bus_id,
                          const rm_rtt_motor_sample_t *sample)
{
    size_t i;
    rm_rtt_motor_desc_t d;
    if (c->requested || c->motor_count == RM_RTT_MAX_MOTORS || !sample ||
        (unsigned)model > RM_RTT_DM4310 || !copy_text(d.name, name, 0) ||
        !copy_text(d.group, group, 0) ||
        manifest_size(c) + 5u + strlen(name) + strlen(group) > RM_RTT_MAX_PAYLOAD)
        return -1;
    for (i = 0; i < c->motor_count; ++i)
        if (!strcmp(c->motors[i].name, name)) return -1;
    d.sample = sample;
    d.model = (uint8_t)model;
    d.bus_id = bus_id;
    c->motors[c->motor_count] = d;
    c->cap_stream_mask |= RM_RTT_STREAM_MOTORS;
    return c->motor_count++;
}

int rm_rtt_register_referee(rm_rtt_t *c, const rm_rtt_referee_sample_t *sample)
{
    if (c->requested || !sample || c->referee) return -1;
    c->referee = sample;
    c->cap_stream_mask |= RM_RTT_STREAM_REFEREE;
    return 0;
}

int rm_rtt_register_shooter(rm_rtt_t *c, const rm_rtt_shooter_sample_t *sample)
{
    if (c->requested || !sample || c->shooter) return -1;
    c->shooter = sample;
    c->cap_stream_mask |= RM_RTT_STREAM_SHOOTER;
    return 0;
}

int rm_rtt_register_supcap(rm_rtt_t *c, const rm_rtt_supcap_sample_t *sample)
{
    if (c->requested || !sample || c->supcap) return -1;
    c->supcap = sample;
    c->cap_stream_mask |= RM_RTT_STREAM_SUPCAP;
    return 0;
}

int rm_rtt_register_param_f32(rm_rtt_t *c, uint16_t id, const char *name,
                             const char *unit, float *value, float min_v, float max_v)
{
    size_t i;
    rm_rtt_param_desc_t d;
    if (c->requested || c->param_count == RM_RTT_MAX_PARAMS || !value ||
        !isfinite(*value) || !isfinite(min_v) || !isfinite(max_v) ||
        min_v > max_v || *value < min_v || *value > max_v ||
        !copy_text(d.name, name, 0) || !copy_text(d.unit, unit, 1) ||
        manifest_size(c) + 16u + strlen(name) + strlen(unit) > RM_RTT_MAX_PAYLOAD)
        return -1;
    for (i = 0; i < c->param_count; ++i)
        if (c->params[i].id == id || c->params[i].value == value ||
            !strcmp(c->params[i].name, name)) return -1;
    d.id = id;
    d.value = value;
    d.min_v = min_v;
    d.max_v = max_v;
    d.baseline_value = *value;
    c->params[c->param_count++] = d;
    return 0;
}

int rm_rtt_bind_sweep_axis(rm_rtt_t *c, const float *angle, float lo, float hi,
                          float limit, rm_rtt_torque_hook_t hook, void *user)
{
    if (c->requested || !angle || !hook || !isfinite(lo) || !isfinite(hi) ||
        !isfinite(limit) || lo >= -0.4f || hi <= 0.4f || limit <= 0) return -1;
    c->sweep_theta_rad = angle;
    c->theta_min = lo;
    c->theta_max = hi;
    c->torque_limit_nm = limit;
    c->torque_hook = hook;
    c->torque_user = user;
    return 0;
}

static uint32_t valid_motor_mask(const rm_rtt_t *c)
{
    return c->motor_count >= 32u ? 0xFFFFFFFFu : ((1u << c->motor_count) - 1u);
}

static void manifest(rm_rtt_t *c, uint32_t now)
{
    uint8_t *start = c->outgoing.payload, *p = text(start, c->vehicle, RM_RTT_TEXT_MAX);
    size_t i;
    uint16_t caps = c->cap_stream_mask;
    uint32_t motor_mask;
    if (c->angles && c->motor_count) caps |= RM_RTT_STREAM_ANGLES;
    c->cap_stream_mask = caps;
    c->sub_stream_mask &= caps;
    motor_mask = c->sub_motor_mask & valid_motor_mask(c);
    c->sub_motor_mask = motor_mask;
    *p++ = (uint8_t)(c->referee != NULL) | (uint8_t)((c->torque_hook != NULL) << 1) | 0x04u;
    *p++ = c->motor_count;
    *p++ = c->param_count;
    rm_rtt_put_u32(p, c->boot.dropped_count);
    p += 4;
    *p++ = c->board_role;
    rm_rtt_put_u16(p, caps);
    rm_rtt_put_u16(p + 2, c->sub_stream_mask);
    rm_rtt_put_u32(p + 4, motor_mask);
    p += 8;
    if (c->torque_hook) {
        const float values[] = {c->theta_min, c->theta_max, c->torque_limit_nm};
        p = floats(p, values, 3);
    }
    for (i = 0; i < c->motor_count; ++i) {
        const rm_rtt_motor_desc_t *d = &c->motors[i];
        rm_rtt_put_u16(p, d->bus_id);
        p[2] = d->model;
        p = text(p + 3, d->name, RM_RTT_TEXT_MAX);
        p = text(p, d->group, RM_RTT_TEXT_MAX);
    }
    for (i = 0; i < c->param_count; ++i) {
        const rm_rtt_param_desc_t *d = &c->params[i];
        const float values[] = {d->min_v, d->max_v, d->baseline_value};
        rm_rtt_put_u16(p, d->id);
        p = floats(p + 2, values, 3);
        p = text(p, d->name, RM_RTT_TEXT_MAX);
        p = text(p, d->unit, RM_RTT_TEXT_MAX);
    }
    c->announced = (uint8_t)emit(c, MSG_MANIFEST, now, (size_t)(p - start));
}

static void snapshot(rm_rtt_t *c, uint32_t now)
{
    uint8_t *p = c->outgoing.payload;
    size_t i;
    *p++ = c->param_count;
    for (i = 0; i < c->param_count; ++i) {
        rm_rtt_put_u16(p, c->params[i].id);
        rm_rtt_put_f32(p + 2, *c->params[i].value);
        p += 6;
    }
    emit(c, MSG_PARAM_SNAPSHOT, now, 1u + 6u * c->param_count);
}

void rm_rtt_log(rm_rtt_t *c, uint32_t now, rm_rtt_level_t level,
                const char *tag, const char *message)
{
    uint8_t *p = c->outgoing.payload;
    if (!tag || !message || (unsigned)level > RM_RTT_ERROR) return;
    if (c->announced && !(c->sub_stream_mask & RM_RTT_STREAM_LOGS)) return;
    *p++ = (uint8_t)level;
    p = text(p, tag, RM_RTT_TEXT_MAX);
    p = text(p, message, 255u);
    emit(c, MSG_LOG, now, (size_t)(p - c->outgoing.payload));
}

void rm_rtt_publish_telemetry(rm_rtt_t *c, uint32_t now, const rm_rtt_health_sample_t *h)
{
    uint8_t *start = c->outgoing.payload, *p = start;
    size_t i;
    if ((c->sub_stream_mask & RM_RTT_STREAM_MOTORS) && c->motor_count) {
        const int send_angles = (c->angles != NULL) && ((c->sub_stream_mask & RM_RTT_STREAM_ANGLES) != 0u);
        uint8_t selected = 0;
        p = start + 1;
        for (i = 0; i < c->motor_count; ++i) {
            const rm_rtt_motor_sample_t *m;
            float values[5];
            if (!(c->sub_motor_mask & (1u << i))) continue;
            m = c->motors[i].sample;
            values[0] = m->theta_rad;
            values[1] = m->omega_rad_s;
            values[2] = m->tau_desired_nm;
            values[3] = m->tau_actual_nm;
            values[4] = m->temp_c;
            *p++ = (uint8_t)i;
            *p++ = !!m->online;
            rm_rtt_put_u32(p, m->fault_code);
            p = floats(p + 4, values, 5);
            if (send_angles) {
                const rm_rtt_angle_t *a = &c->angles[i];
                const int valid = m->online && a->source > RM_ANGLE_INACTIVE &&
                    a->source <= RM_ANGLE_WORLD && isfinite(a->target_rad) && isfinite(a->feedback_rad);
                *p++ = valid ? (uint8_t)a->source : 0u;
                rm_rtt_put_f32(p, valid ? a->target_rad : 0.0f);
                rm_rtt_put_f32(p + 4, valid ? a->feedback_rad : m->theta_rad);
                p += 8;
            }
            ++selected;
        }
        if (selected) {
            start[0] = (uint8_t)(selected | (send_angles ? 0x80u : 0u));
            emit(c, MSG_MOTOR_BATCH, now, (size_t)(p - start));
        }
    }
    if (c->referee && (c->sub_stream_mask & RM_RTT_STREAM_REFEREE)) {
        const rm_rtt_referee_sample_t *r = c->referee;
        const float values[] = {r->power_w, r->power_limit_w, r->buffer_j, r->heat};
        start[0] = !!r->online;
        rm_rtt_put_u16(start + 1, r->hp);
        rm_rtt_put_u16(start + 3, r->max_hp);
        floats(start + 5, values, 4);
        emit(c, MSG_REFEREE, now, 21);
    }
    if (c->shooter && (c->sub_stream_mask & RM_RTT_STREAM_SHOOTER)) {
        const rm_rtt_shooter_sample_t *s = c->shooter;
        const float values[] = {
            s->fric_left_ref, s->fric_left_fdb,
            s->fric_right_ref, s->fric_right_fdb,
            s->trigger_speed, s->trigger_current
        };
        start[0] = !!s->enabled;
        start[1] = !!s->armed;
        start[2] = !!s->fric_at_speed;
        start[3] = !!s->heat_allowed;
        start[4] = s->mode;
        start[5] = s->jam_state;
        start[6] = s->fault;
        start[7] = 0u;
        rm_rtt_put_u16(start + 8, s->heat);
        rm_rtt_put_u16(start + 10, s->heat_limit);
        rm_rtt_put_u32(start + 12, s->jam_count);
        floats(start + 16, values, 6);
        emit(c, MSG_SHOOTER, now, 40);
    }
    if (c->supcap && (c->sub_stream_mask & RM_RTT_STREAM_SUPCAP)) {
        const rm_rtt_supcap_sample_t *sc = c->supcap;
        const float values[] = {
            sc->cap_energy_pct, sc->chassis_power_w, sc->power_limit_w,
            sc->referee_limit_w, sc->final_limit_w, sc->energy_buffer_j
        };
        start[0] = !!sc->online;
        start[1] = !!sc->output_disabled;
        start[2] = !!sc->using_cap;
        start[3] = !!sc->boost_enabled;
        start[4] = sc->state;
        start[5] = sc->status_flags;
        floats(start + 6, values, 6);
        emit(c, MSG_SUPCAP, now, 30);
    }
    if (h && (c->sub_stream_mask & RM_RTT_STREAM_HEALTH)) {
        rm_rtt_put_f32(start, h->cpu_pct);
        rm_rtt_put_u32(start + 4, h->can_error_count);
        emit(c, MSG_HEALTH, now, 8);
    }
}

static int flush_samples(rm_rtt_t *c, uint32_t now)
{
    size_t n;
    if (!c->chunk_count) return 1;
    n = 1u + 28u * c->chunk_count;
    c->chunk[0] = c->chunk_count;
    memcpy(c->outgoing.payload, c->chunk, n);
    c->chunk_count = 0;
    return emit(c, MSG_SYSID_CHUNK, now, n);
}

static void end_sweep(rm_rtt_t *c, uint32_t now, rm_rtt_status_t status, const char *reason)
{
    uint8_t *p = c->outgoing.payload;
    c->sweep_active = 0;
    c->torque_hook(c->torque_user, 0.0f);
    if (!flush_samples(c, now)) status = RM_RTT_ABORTED;
    p[0] = 0;
    p[1] = (uint8_t)status;
    rm_rtt_put_u32(p + 2, c->sample_count);
    emit(c, MSG_SYSID_CHUNK, now, 6);
    if (reason) rm_rtt_log(c, now, RM_RTT_WARN, "watchdog", reason);
}

static int check_sweep(rm_rtt_t *c, uint32_t now, float angle)
{
    if (!c->sweep_active) return 0;
    if (now - c->last_heartbeat_ms > RM_RTT_HEARTBEAT_TIMEOUT_MS) {
        end_sweep(c, now, RM_RTT_ABORTED, "heartbeat timeout > 200 ms");
    } else if (!isfinite(angle) || angle <= c->theta_min || angle >= c->theta_max) {
        end_sweep(c, now, RM_RTT_ABORTED, "unsafe encoder angle [rad]");
    } else if (now - c->sweep_start_ms > RM_RTT_SWEEP_DURATION_MS) {
        end_sweep(c, now, RM_RTT_ABORTED, "incomplete 1 ms sweep");
    }
    return c->sweep_active;
}

float rm_rtt_sweep_reference_rad(const rm_rtt_t *c, uint32_t now)
{
    uint32_t elapsed = now - c->sweep_start_ms;
    if (!c->sweep_active || elapsed >= RM_RTT_SWEEP_STATIC_MS) return 0.0f;
    return ((float)(elapsed / 2000u) - 1.0f) * 0.4f;
}

int rm_rtt_step_sweep(rm_rtt_t *c, uint32_t now, float angle, float *tau)
{
    uint32_t elapsed;
    *tau = 0.0f;
    if (!check_sweep(c, now, angle)) return 0;
    elapsed = now - c->sweep_start_ms;
    if (elapsed >= RM_RTT_SWEEP_STATIC_MS && elapsed < RM_RTT_SWEEP_DURATION_MS) {
        double t = (elapsed - RM_RTT_SWEEP_STATIC_MS) / 1000.0;
        double phase = 6.283185307179586 * t;
        *tau = c->amplitude_nm * (float)(0.5 * sin(phase) + 0.25 * sin(3 * phase) +
                                         0.16 * sin(7 * phase) + 0.09 * sin(13 * phase));
    }
    c->torque_hook(c->torque_user, *tau);
    return 1;
}

int rm_rtt_record_sysid(rm_rtt_t *c, const rm_rtt_sysid_sample_t *s)
{
    uint8_t *p;
    const float values[] = {s->theta_ref, s->theta_imu, s->omega_imu,
                            s->theta_enc, s->omega_enc, s->tau_cmd};
    size_t i;
    if (!check_sweep(c, s->t_ms, s->theta_enc)) return 0;
    if (s->t_ms - c->sweep_start_ms != c->sample_count + 1u) {
        end_sweep(c, s->t_ms, RM_RTT_ABORTED, "missing 1 ms sample");
        return 0;
    }
    for (i = 0; i < 6u; ++i) {
        if (!isfinite(values[i])) {
            end_sweep(c, s->t_ms, RM_RTT_ABORTED, "nonfinite sweep sample");
            return 0;
        }
    }
    p = c->chunk + 1u + 28u * c->chunk_count++;
    rm_rtt_put_u32(p, s->t_ms);
    floats(p + 4, values, 6);
    ++c->sample_count;
    if (c->chunk_count == RM_RTT_SYSID_BATCH && !flush_samples(c, s->t_ms)) {
        end_sweep(c, s->t_ms, RM_RTT_ABORTED, "sweep transport overrun");
        return 0;
    }
    if (c->sample_count == RM_RTT_SWEEP_DURATION_MS)
        end_sweep(c, s->t_ms, RM_RTT_OK, NULL);
    return 1;
}

static void command(rm_rtt_t *c, uint32_t now)
{
    const rm_rtt_frame_t *f = &c->incoming;
    uint8_t *p = c->outgoing.payload, clamped = 0;
    uint16_t id = 0;
    float effective = 0, amplitude;
    rm_rtt_status_t status = RM_RTT_INVALID;
    if (f->msg_type == MSG_CMD_GET_MANIFEST && !f->payload_len) {
        if (c->requested && c->boot.used) {
            /* 已经握手过再次重连时，优先清空过期积压避免日志雪崩卡住 MANIFEST。 */
            c->boot.head = c->boot.used = 0;
        }
        c->requested = 1;
        c->announced = 0;
        return;
    }
    /* A manifest retry must never mask an emergency stop in the same read. */
    if (f->boot_id != c->boot_id ||
        (!c->announced && f->msg_type != MSG_CMD_SWEEP_STOP)) return;
    switch (f->msg_type) {
    case MSG_CMD_HEARTBEAT:
        if (!f->payload_len) {
            c->last_heartbeat_ms = now;
            c->heartbeat_seen = 1;
        }
        return;
    case MSG_CMD_SET_PARAM:
        if (f->payload_len == 6) {
            id = rm_rtt_get_u16(f->payload);
            status = rm_rtt_set_param(c, id, rm_rtt_get_f32(f->payload + 2),
                                      &clamped, &effective);
        }
        break;
    case MSG_CMD_RESET_PARAMS:
        if (!f->payload_len) {
            status = c->sweep_active ? RM_RTT_BUSY : RM_RTT_OK;
            if (status == RM_RTT_OK) rm_rtt_reset_params(c);
        }
        break;
    case MSG_CMD_SWEEP_START:
        if (f->payload_len != 4) break;
        amplitude = rm_rtt_get_f32(f->payload);
        if (c->sweep_active) status = RM_RTT_BUSY;
        else if (!c->torque_hook || !c->heartbeat_seen ||
                 now - c->last_heartbeat_ms > RM_RTT_HEARTBEAT_TIMEOUT_MS)
            status = RM_RTT_UNAVAILABLE;
        else if (isfinite(amplitude) && amplitude > 0 && amplitude <= c->torque_limit_nm &&
                 isfinite(*c->sweep_theta_rad) && *c->sweep_theta_rad > c->theta_min &&
                 *c->sweep_theta_rad < c->theta_max) {
            c->sweep_active = 1;
            c->sweep_start_ms = now;
            c->sample_count = c->chunk_count = 0;
            c->amplitude_nm = amplitude;
            status = RM_RTT_OK;
        }
        break;
    case MSG_CMD_SWEEP_STOP:
        if (!f->payload_len) {
            if (c->sweep_active) end_sweep(c, now, RM_RTT_ABORTED, NULL);
            status = RM_RTT_OK;
        }
        break;
    case MSG_CMD_SET_SUBSCRIPTION:
        if (f->payload_len == 6) {
            c->sub_stream_mask = rm_rtt_get_u16(f->payload) & c->cap_stream_mask;
            c->sub_motor_mask = rm_rtt_get_u32(f->payload + 2) & valid_motor_mask(c);
            status = RM_RTT_OK;
        }
        break;
    default:
        return;
    }
    p[0] = f->msg_type;
    p[1] = (uint8_t)status;
    p[2] = clamped;
    rm_rtt_put_u32(p + 3, f->seq);
    rm_rtt_put_u16(p + 7, id);
    rm_rtt_put_f32(p + 9, effective);
    emit(c, MSG_ACK, now, 13);
    if (status == RM_RTT_OK && f->msg_type == MSG_CMD_RESET_PARAMS) snapshot(c, now);
}

void rm_rtt_poll(rm_rtt_t *c, uint32_t now)
{
    uint8_t bytes[256];
    size_t i, n = 0;
    if (c->sweep_active) check_sweep(c, now, *c->sweep_theta_rad);
    if (c->io.read) n = c->io.read(c->io.user, bytes, sizeof(bytes));
    for (i = 0; i < n; ++i)
        if (rm_rtt_decoder_feed(&c->decoder, bytes[i], &c->incoming)) command(c, now);
    if (!c->requested) return;
    for (i = 0; i < 8 && c->boot.used; ++i)
        if (!rm_rtt_boot_flush_one(&c->boot, &c->io, c->wire)) return;
    if (!c->boot.used && !c->announced) {
        manifest(c, now);
        if (c->announced) snapshot(c, now);
    }
}
