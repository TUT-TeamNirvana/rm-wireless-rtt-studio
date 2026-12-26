#include "rm_tuning.h"
#include <assert.h>
#include <math.h>

static rm_tuning_t node;
static uint8_t in[512], out[32768];
static rm_rtt_memory_io_t io = {in, out, 0, 0, sizeof(out)};
static rm_rtt_decoder_t decoder;
static rm_rtt_frame_t ack;
static unsigned requests, watchdogs;

static void send(uint8_t type, uint32_t time, float value)
{
    rm_rtt_frame_t f = {1, type, 9, ++requests, time, 0, {0}};
    rm_rtt_frame_t received;
    size_t i;
    if (type == MSG_CMD_SET_PARAM) {
        f.payload_len = 6;
        rm_rtt_put_u16(f.payload, 17);
        rm_rtt_put_f32(f.payload + 2, value);
    }
    if (type == MSG_CMD_SWEEP_START) {
        f.payload_len = 4;
        rm_rtt_put_f32(f.payload, value);
    }
    io.rx_used = rm_rtt_frame_encode(&f, in, sizeof(in));
    assert(io.rx_used > 0);
    rm_tuning_poll(&node, time);
    for (i = 0; i < io.tx_used; ++i)
        if (rm_rtt_decoder_feed(&decoder, out[i], &received)) {
            if (received.msg_type == MSG_MANIFEST)
                assert((received.payload[1 + received.payload[0]] & 0x0a) == 0x0a);
            if (received.msg_type == MSG_ACK) ack = received;
            if (received.msg_type == MSG_LOG && received.payload[0] == RM_RTT_WARN)
                ++watchdogs;
        }
    io.tx_used = 0;
}

static void check(uint8_t status, uint8_t clamped, float effective)
{
    assert(ack.payload_len == 13 && ack.payload[1] == status && ack.payload[2] == clamped);
    assert(rm_rtt_get_u32(ack.payload + 3) == requests);
    assert(rm_rtt_get_f32(ack.payload + 9) == effective);
}

static void torque(void *user, float value) { *(float *)user = value; }

static void check_stop_during_manifest_retry(float *applied)
{
    rm_rtt_frame_t f = {1, MSG_CMD_GET_MANIFEST, 9, ++requests, 0, 0, {0}};
    size_t first, second;
    float tau;
    send(MSG_CMD_HEARTBEAT, 13000, 0);
    send(MSG_CMD_SWEEP_START, 13000, 1);
    for (unsigned ms = 13050; ms <= 19000; ms += 50) send(MSG_CMD_HEARTBEAT, ms, 0);
    assert(rm_rtt_step_sweep(&node, 19001, 0, &tau) && *applied != 0);
    first = rm_rtt_frame_encode(&f, in, sizeof(in));
    f.msg_type = MSG_CMD_SWEEP_STOP;
    f.seq = ++requests;
    second = rm_rtt_frame_encode(&f, in + first, sizeof(in) - first);
    assert(first && second);
    io.rx_used = first + second;
    rm_tuning_poll(&node, 19002);
    assert(!node.sweep_active && *applied == 0 && node.link.announced);
    io.tx_used = 0;
}

static void check_complete_capture(float *applied)
{
    uint32_t tick, count = 0;
    unsigned complete = 0;
    rm_rtt_sysid_sample_t sample = {0};
    rm_rtt_frame_t frame;
    send(MSG_CMD_HEARTBEAT, 20000, 0);
    send(MSG_CMD_SWEEP_START, 20000, 1);
    check(RM_RTT_OK, 0, 0);
    for (tick = 0; tick < 15000u; ++tick) {
        uint32_t now = 20000u + tick;
        if (tick % 50u == 0) send(MSG_CMD_HEARTBEAT, now, 0);
        assert(rm_rtt_step_sweep(&node, now, 0, &sample.tau_cmd));
        sample.t_ms = now + 1;
        sample.theta_ref = rm_rtt_sweep_reference_rad(&node, now);
        if (tick < 6000u) {
            assert(sample.theta_ref == ((float)(tick / 2000) - 1) * 0.4f);
            assert(sample.tau_cmd == 0);
        } else {
            assert(sample.theta_ref == 0 && fabsf(sample.tau_cmd) <= 1);
        }
        assert(rm_rtt_record_sysid(&node, &sample));
        for (size_t i = 0; i < io.tx_used; ++i) {
            if (!rm_rtt_decoder_feed(&decoder, out[i], &frame)) continue;
            assert(frame.msg_type == MSG_SYSID_CHUNK);
            if (frame.payload[0]) {
                assert(frame.payload[0] == 12 && frame.payload_len == 337);
                for (unsigned j = 0; j < 12; ++j) {
                    ++count;
                    assert(rm_rtt_get_u32(frame.payload + 1 + 28 * j) == 20000u + count);
                }
            } else {
                assert(frame.payload[1] == RM_RTT_OK && frame.payload_len == 6);
                assert(rm_rtt_get_u32(frame.payload + 2) == 15000u);
                ++complete;
            }
        }
        io.tx_used = 0;
    }
    assert(count == 15000 && complete == 1 && !node.sweep_active && *applied == 0);
}

int main(void)
{
    float gain = 2, angle = 0, applied = 0, tau = 0;
    rm_tuning_early_init(&node, 9, rm_rtt_memory_io(&io));
    assert(rm_tuning_register_param_f32(&node, 17, "gain", "1", &gain, 1, 3) == 0);
    assert(rm_tuning_register_param_f32(&node, 18, "bad", "1", &gain, NAN, 3) < 0);
    assert(rm_rtt_bind_sweep_axis(&node, &angle, -1, 1, 2, torque, &applied) == 0);
    send(MSG_CMD_GET_MANIFEST, 0, 0);
    send(MSG_CMD_SET_PARAM, 1, NAN);
    check(RM_RTT_INVALID, 0, 2);
    assert(gain == 2);
    send(MSG_CMD_SET_PARAM, 2, INFINITY);
    check(RM_RTT_INVALID, 0, 2);
    send(MSG_CMD_SET_PARAM, 3, 99);
    check(RM_RTT_OK, 1, 3);
    assert(gain == 3);
    send(MSG_CMD_SET_PARAM, 4, -99);
    check(RM_RTT_OK, 1, 1);
    assert(gain == 1);
    send(MSG_CMD_RESET_PARAMS, 5, 0);
    check(RM_RTT_OK, 0, 0);
    assert(gain == 2);
    send(MSG_CMD_SWEEP_START, 6, 1);
    check(RM_RTT_UNAVAILABLE, 0, 0);
    send(MSG_CMD_HEARTBEAT, 7, 0);
    send(MSG_CMD_SWEEP_START, 7, 1);
    check(RM_RTT_OK, 0, 0);
    send(MSG_CMD_SET_PARAM, 8, 3);
    check(RM_RTT_BUSY, 0, 2);
    send(MSG_CMD_HEARTBEAT, 6008, 0);
    /* Start a new sweep after the first link loss. */
    assert(watchdogs == 1 && !node.sweep_active);
    send(MSG_CMD_SWEEP_START, 6010, 1);
    check(RM_RTT_OK, 0, 0);
    for (unsigned ms = 6060; ms <= 12010; ms += 50) send(MSG_CMD_HEARTBEAT, ms, 0);
    assert(rm_rtt_step_sweep(&node, 12210, 0, &tau));
    assert(tau != 0 && applied == tau);
    assert(!rm_rtt_step_sweep(&node, 12211, 0, &tau) && tau == 0 && applied == 0);
    send(MSG_CMD_HEARTBEAT, 12211, 0);
    assert(watchdogs == 2);
    send(MSG_CMD_SWEEP_START, 12212, 1);
    assert(!rm_rtt_step_sweep(&node, 12212, NAN, &tau) && tau == 0 && applied == 0);
    send(MSG_CMD_SWEEP_START, 12213, 1);
    angle = 1;
    rm_tuning_poll(&node, 12214);
    assert(!node.sweep_active && applied == 0);
    angle = 0;
    check_stop_during_manifest_retry(&applied);
    check_complete_capture(&applied);
    return 0;
}
