#include "rm_rtt_protocol.h"
#include <float.h>
#include <string.h>

#if FLT_RADIX != 2 || FLT_MANT_DIG != 24 || FLT_MAX_EXP != 128
#error RTT requires IEEE binary32 float
#endif
typedef char rm_rtt_float_size_check[sizeof(float) == 4u ? 1 : -1];

uint16_t rm_rtt_crc16(const uint8_t *bytes, size_t n)
{
    uint16_t crc = 0xffffu;
    size_t i;
    unsigned bit;
    for (i = 0; i < n; ++i) {
        crc ^= (uint16_t)((uint16_t)bytes[i] << 8);
        for (bit = 0; bit < 8; ++bit) {
            uint16_t polynomial = (crc & 0x8000u) ? 0x1021u : 0u;
            crc = (uint16_t)((uint32_t)crc << 1) ^ polynomial;
        }
    }
    return crc;
}

uint16_t rm_rtt_get_u16(const uint8_t *p)
{
    return (uint16_t)(p[0] | (uint16_t)((uint16_t)p[1] << 8));
}

uint32_t rm_rtt_get_u32(const uint8_t *p)
{
    return (uint32_t)rm_rtt_get_u16(p) | ((uint32_t)rm_rtt_get_u16(p + 2) << 16);
}

float rm_rtt_get_f32(const uint8_t *p)
{
    uint32_t bits = rm_rtt_get_u32(p);
    float value;
    memcpy(&value, &bits, sizeof(value));
    return value;
}

void rm_rtt_put_u16(uint8_t *p, uint16_t value)
{
    p[0] = (uint8_t)value;
    p[1] = (uint8_t)(value >> 8);
}

void rm_rtt_put_u32(uint8_t *p, uint32_t value)
{
    rm_rtt_put_u16(p, (uint16_t)value);
    rm_rtt_put_u16(p + 2, (uint16_t)(value >> 16));
}

void rm_rtt_put_f32(uint8_t *p, float value)
{
    uint32_t bits;
    memcpy(&bits, &value, sizeof(bits));
    rm_rtt_put_u32(p, bits);
}

size_t rm_rtt_frame_encode(const rm_rtt_frame_t *f, uint8_t *wire,
                           size_t capacity)
{
    uint8_t raw[RM_RTT_MAX_RAW];
    size_t code_at = 0, out = 1, i, size;
    uint8_t code = 1;
    if (f->version != RM_RTT_VERSION || f->payload_len > RM_RTT_MAX_PAYLOAD ||
        capacity < 2u) return 0;
    size = RM_RTT_HEADER_SIZE + f->payload_len;
    raw[0] = f->version;
    raw[1] = f->msg_type;
    rm_rtt_put_u16(raw + 2, f->boot_id);
    rm_rtt_put_u32(raw + 4, f->seq);
    rm_rtt_put_u32(raw + 8, f->mcu_ms);
    rm_rtt_put_u16(raw + 12, f->payload_len);
    memcpy(raw + RM_RTT_HEADER_SIZE, f->payload, f->payload_len);
    rm_rtt_put_u16(raw + size, rm_rtt_crc16(raw, size));
    for (i = 0; i < size + 2u; ++i) {
        if (out >= capacity) return 0;
        if (raw[i]) {
            wire[out++] = raw[i];
            ++code;
        }
        if (!raw[i] || code == 255u) {
            if (out >= capacity) return 0;
            wire[code_at] = code;
            code_at = out++;
            code = 1;
        }
    }
    if (out >= capacity) return 0;
    wire[code_at] = code;
    wire[out++] = 0;
    return out;
}

static int decode(rm_rtt_decoder_t *d, size_t n, rm_rtt_frame_t *f)
{
    size_t i = 0, out = 0, len;
    while (i < n) {
        uint8_t code = d->wire[i++];
        size_t count = (size_t)(code - 1u);
        if (!code || count > n - i || count > RM_RTT_MAX_RAW - out) return 0;
        memcpy(d->raw + out, d->wire + i, count);
        i += count;
        out += count;
        if (i < n && code != 255u) {
            if (out == RM_RTT_MAX_RAW) return 0;
            d->raw[out++] = 0;
        }
    }
    if (out < RM_RTT_HEADER_SIZE + 2u || d->raw[0] != RM_RTT_VERSION) return 0;
    len = rm_rtt_get_u16(d->raw + 12);
    if (len > RM_RTT_MAX_PAYLOAD || out != RM_RTT_HEADER_SIZE + len + 2u ||
        rm_rtt_crc16(d->raw, out - 2u) != rm_rtt_get_u16(d->raw + out - 2u)) return 0;
    f->version = d->raw[0];
    f->msg_type = d->raw[1];
    f->boot_id = rm_rtt_get_u16(d->raw + 2);
    f->seq = rm_rtt_get_u32(d->raw + 4);
    f->mcu_ms = rm_rtt_get_u32(d->raw + 8);
    f->payload_len = (uint16_t)len;
    memcpy(f->payload, d->raw + RM_RTT_HEADER_SIZE, len);
    return 1;
}

int rm_rtt_decoder_feed(rm_rtt_decoder_t *d, uint8_t b, rm_rtt_frame_t *f)
{
    size_t n;
    if (b) {
        if (d->discarding) return 0;
        if (d->used == RM_RTT_MAX_WIRE - 1u) {
            d->discarding = 1;
            d->used = 0;
            ++d->rejected;
        } else {
            d->wire[d->used++] = b;
        }
        return 0;
    }
    n = d->used;
    d->used = 0;
    if (d->discarding || !n) {
        d->discarding = 0;
        return 0;
    }
    if (decode(d, n, f)) return 1;
    ++d->rejected;
    return 0;
}
