#include "rm_rtt_link.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

int main(int argc, char **argv)
{
    rm_rtt_frame_t a = {1, MSG_LOG, 0x1234, 0x89abcdefu, 0x10203040u,
                        RM_RTT_MAX_PAYLOAD, {0}};
    rm_rtt_frame_t b;
    rm_rtt_decoder_t decoder = {0};
    uint8_t wire[RM_RTT_MAX_WIRE], joined[2 * RM_RTT_MAX_WIRE];
    size_t i, at, n, step, seen = 0;
    for (i = 0; i < sizeof(a.payload); ++i) a.payload[i] = (uint8_t)(i % 255u + 1u);
    a.payload[600] = 0;
    n = rm_rtt_frame_encode(&a, wire, sizeof(wire));
    assert(n > sizeof(a.payload) && wire[n - 1] == 0);
    assert(rm_rtt_crc16((const uint8_t *)"123456789", 9) == 0x29b1);
    if (argc == 2 && strcmp(argv[1], "--vector") == 0) {
        for (i = 0; i < n; ++i) printf("%02x", wire[i]);
        puts("");
        return 0;
    }
    if (argc == 2 && strcmp(argv[1], "--decode") == 0) {
        unsigned byte;
        while (scanf("%2x", &byte) == 1)
            if (rm_rtt_decoder_feed(&decoder, (uint8_t)byte, &b)) {
                printf("%u %u %lu %lu %u\n", (unsigned)b.msg_type, (unsigned)b.boot_id,
                       (unsigned long)b.seq, (unsigned long)b.mcu_ms, (unsigned)b.payload_len);
                for (i = 0; i < b.payload_len; ++i) printf("%02x", b.payload[i]);
                puts("");
                return 0;
            }
        return 1;
    }
    memcpy(joined, wire, n);
    memcpy(joined + n, wire, n);
    for (at = 0, step = 1; at < 2 * n; step = step % 3 + 1) {
        for (i = 0; i < step && at < 2 * n; ++i, ++at)
            if (rm_rtt_decoder_feed(&decoder, joined[at], &b)) {
                ++seen;
                assert(b.boot_id == a.boot_id && b.seq == a.seq && b.mcu_ms == a.mcu_ms);
                assert(b.msg_type == a.msg_type && b.payload_len == a.payload_len);
                assert(memcmp(b.payload, a.payload, a.payload_len) == 0);
            }
    }
    assert(seen == 2 && decoder.rejected == 0);
    wire[40] ^= 1;
    for (i = 0; i < n; ++i) assert(!rm_rtt_decoder_feed(&decoder, wire[i], &b));
    assert(decoder.rejected == 1);
    for (i = 0; i < RM_RTT_MAX_WIRE * 2u; ++i)
        assert(!rm_rtt_decoder_feed(&decoder, 1, &b));
    assert(!rm_rtt_decoder_feed(&decoder, 0, &b));
    for (i = 0; i < n; ++i)
        assert(rm_rtt_decoder_feed(&decoder, joined[i], &b) == (i == n - 1u));
    assert(decoder.rejected == 2);
    return 0;
}
