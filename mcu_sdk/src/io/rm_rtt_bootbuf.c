#include "rm_rtt_link.h"

int rm_rtt_boot_push(rm_rtt_bootbuf_t *b, const uint8_t *wire, size_t n)
{
    size_t tail = (b->head + b->used) % RM_RTT_BOOT_CAPACITY;
    size_t i;
    if (!n || n > RM_RTT_MAX_WIRE || n + 2u > RM_RTT_BOOT_CAPACITY - b->used) {
        ++b->dropped_count;
        return 0;
    }
    b->bytes[tail] = (uint8_t)n;
    b->bytes[(tail + 1u) % RM_RTT_BOOT_CAPACITY] = (uint8_t)(n >> 8);
    for (i = 0; i < n; ++i)
        b->bytes[(tail + 2u + i) % RM_RTT_BOOT_CAPACITY] = wire[i];
    b->used += n + 2u;
    return 1;
}

int rm_rtt_boot_flush_one(rm_rtt_bootbuf_t *b, const rm_rtt_io_t *io,
                           uint8_t *scratch)
{
    size_t i, n;
    if (!b->used || !io->write) return 0;
    n = b->bytes[b->head] |
        ((size_t)b->bytes[(b->head + 1u) % RM_RTT_BOOT_CAPACITY] << 8);
    for (i = 0; i < n; ++i)
        scratch[i] = b->bytes[(b->head + 2u + i) % RM_RTT_BOOT_CAPACITY];
    if (io->write(io->user, scratch, n) != n) return 0;
    b->head = (b->head + 2u + n) % RM_RTT_BOOT_CAPACITY;
    b->used -= n + 2u;
    return 1;
}
