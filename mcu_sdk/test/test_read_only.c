#include "rm_rtt_link.h"
#include <assert.h>

static rm_rtt_t node;
static uint8_t in[256], out[4096];
static rm_rtt_memory_io_t io = {in, out, 0, 0, sizeof(out)};

static void send_frame(uint8_t type, uint16_t len)
{
    rm_rtt_frame_t f = {1, type, 9, 1, 0, len, {0}};
    if (len == 6) rm_rtt_put_u16(f.payload, 17);
    if (len) rm_rtt_put_f32(f.payload + len - 4, 1.0f);
    io.tx_used = 0;
    io.rx_used = rm_rtt_frame_encode(&f, in, sizeof(in));
    assert(io.rx_used);
    rm_rtt_poll(&node, 1);
    assert(!io.rx_used);
}

int main(void)
{
    rm_rtt_motor_sample_t motor = {0};
    float gain = 2;
    unsigned i;
    const uint16_t lengths[] = {6, 0, 4, 0};
    rm_rtt_early_init(&node, 9, rm_rtt_memory_io(&io));
    assert(!rm_rtt_register_param_f32(&node, 17, "gain", "1", &gain, 1, 3));
    motor.tau_desired_nm = 0.125f;
    assert(!rm_rtt_register_motor(&node, "Pitch", "Gimbal", RM_RTT_DM4310, 1, &motor));
    gain = 2.5f;
    send_frame(MSG_CMD_GET_MANIFEST, 0);
    assert(node.announced && io.tx_used);
    {
        rm_rtt_decoder_t decoder = {0};
        rm_rtt_frame_t frame;
        int seen = 0;
        for (i = 0; i < io.tx_used; ++i) {
            if (!rm_rtt_decoder_feed(&decoder, out[i], &frame)) continue;
            if (frame.msg_type == MSG_MANIFEST) {
                assert(!(frame.payload[1 + frame.payload[0]] & 0x0a));
                seen |= 1;
            } else if (frame.msg_type == MSG_PARAM_SNAPSHOT) {
                assert(frame.payload[0] == 1 && rm_rtt_get_f32(frame.payload + 3) == gain);
                seen |= 2;
            }
        }
        assert(seen == 3);
    }
    gain = 2.75f;
    send_frame(MSG_CMD_GET_PARAMS, 7);
    assert(!io.tx_used);
    send_frame(MSG_CMD_GET_PARAMS, 8);
    {
        rm_rtt_decoder_t decoder = {0};
        rm_rtt_frame_t frame;
        int replies = 0;
        for (i = 0; i < io.tx_used; ++i) {
            if (!rm_rtt_decoder_feed(&decoder, out[i], &frame)) continue;
            ++replies;
            assert(frame.msg_type == MSG_RECORDING_SNAPSHOT && frame.payload_len == 15);
            assert(rm_rtt_get_u32(frame.payload) == 0 && rm_rtt_get_f32(frame.payload + 4) == 1.f);
            assert(frame.payload[8] == 1 && rm_rtt_get_u16(frame.payload + 9) == 17);
            assert(rm_rtt_get_f32(frame.payload + 11) == gain && gain == 2.75f);
        }
        assert(replies == 1 && node.announced);
    }
    gain = 2.5f;
    send_frame(0x86, 0);
    for (i = 0; i < 4; ++i) {
        send_frame((uint8_t)(0x82 + i), lengths[i]);
        assert(gain == 2.5f && motor.tau_desired_nm == 0.125f && !io.tx_used);
    }
    send_frame(MSG_CMD_SET_SUBSCRIPTION, 6);
    assert(io.tx_used && gain == 2.5f);
    return 0;
}
