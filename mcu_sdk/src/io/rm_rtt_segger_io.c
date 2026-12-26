#include "rm_rtt_link.h"
#include <string.h>

static size_t memory_read(void *user, uint8_t *bytes, size_t n)
{
    rm_rtt_memory_io_t *m = user;
    if (!m->rx_used) return 0;
    if (n > m->rx_used) n = m->rx_used;
    memcpy(bytes, m->rx, n);
    m->rx_used -= n;
    memmove(m->rx, m->rx + n, m->rx_used);
    return n;
}

static size_t memory_write(void *user, const uint8_t *bytes, size_t n)
{
    rm_rtt_memory_io_t *m = user;
    if (n > m->tx_capacity - m->tx_used) return 0;
    memcpy(m->tx + m->tx_used, bytes, n);
    m->tx_used += n;
    return n;
}

rm_rtt_io_t rm_rtt_memory_io(rm_rtt_memory_io_t *memory)
{
    rm_rtt_io_t ops = {memory, memory_read, memory_write};
    return ops;
}

#ifdef RM_RTT_USE_SEGGER
extern unsigned SEGGER_RTT_Read(unsigned index, void *buffer, unsigned count);
extern unsigned SEGGER_RTT_Write(unsigned index, const void *buffer, unsigned count);

static size_t segger_read(void *user, uint8_t *bytes, size_t n)
{
    return SEGGER_RTT_Read(((rm_rtt_segger_io_t *)user)->channel, bytes, (unsigned)n);
}

static size_t segger_write(void *user, const uint8_t *bytes, size_t n)
{
    /* Configure both channels for binary data, with UP in NO_BLOCK_SKIP mode. */
    return SEGGER_RTT_Write(((rm_rtt_segger_io_t *)user)->channel, bytes, (unsigned)n);
}
#endif

rm_rtt_io_t rm_rtt_segger_io(rm_rtt_segger_io_t *adapter)
{
#ifdef RM_RTT_USE_SEGGER
    rm_rtt_io_t ops = {adapter, segger_read, segger_write};
#else
    rm_rtt_io_t ops = {adapter, NULL, NULL};
#endif
    return ops;
}
