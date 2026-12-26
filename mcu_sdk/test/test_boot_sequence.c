#include "rm_rtt_link.h"
#include <assert.h>

static rm_rtt_t node;
static uint8_t rx[64], tx[32768];
static rm_rtt_frame_t frame;
static rm_rtt_decoder_t decoder;

int main(void)
{
    rm_rtt_memory_io_t memory = {rx, tx, 0, 0, 0};
    rm_rtt_frame_t get = {1, MSG_CMD_GET_MANIFEST, 0, 1, 0, 0, {0}};
    uint32_t i, tick, last_seq = 0, logged = 0, manifest = 0;
    uint32_t attempted = 1500;
    rm_rtt_early_init(&node, 41, rm_rtt_memory_io(&memory));
    for (i = 0; i < attempted; ++i) rm_rtt_log(&node, i, RM_RTT_INFO, "boot", "init");
    assert(node.boot.used <= RM_RTT_BOOT_CAPACITY && node.boot.dropped_count > 0);
    assert(memory.tx_used == 0 && node.seq == attempted);
    memory.rx_used = rm_rtt_frame_encode(&get, rx, sizeof(rx));
    rm_rtt_poll(&node, attempted);
    assert(node.boot.used && !node.announced && memory.tx_used == 0);
    memory.tx_capacity = sizeof(tx);
    for (tick = attempted + 1; tick < attempted + 200 && !node.announced; ++tick)
        rm_rtt_poll(&node, tick);
    assert(node.announced && !node.boot.used);
    for (i = 0; i < memory.tx_used; ++i)
        if (rm_rtt_decoder_feed(&decoder, tx[i], &frame)) {
            assert(frame.boot_id == 41 && frame.seq > last_seq);
            last_seq = frame.seq;
            if (frame.msg_type == MSG_LOG) {
                assert(frame.mcu_ms == logged && frame.seq == logged + 1);
                ++logged;
            }
            if (frame.msg_type == MSG_MANIFEST) {
                ++manifest;
                assert(frame.seq == attempted + 1);
                assert(rm_rtt_get_u32(frame.payload + 4 + frame.payload[0]) ==
                       node.boot.dropped_count);
            }
        }
    assert(manifest == 1 && logged + node.boot.dropped_count == attempted);
    assert(last_seq == attempted + 2 && decoder.rejected == 0);
    return 0;
}
