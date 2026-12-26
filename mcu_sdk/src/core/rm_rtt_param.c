#include "rm_rtt_link.h"
#include <math.h>

rm_rtt_status_t rm_rtt_set_param(rm_rtt_t *ctx, uint16_t id, float value,
                                 uint8_t *clamped, float *effective)
{
    size_t i;
    *clamped = 0;
    *effective = 0;
    for (i = 0; i < ctx->param_count; ++i) {
        rm_rtt_param_desc_t *p = &ctx->params[i];
        if (p->id != id) continue;
        *effective = *p->value;
        if (!isfinite(value)) return RM_RTT_INVALID;
        if (ctx->sweep_active) return RM_RTT_BUSY;
        if (value < p->min_v || value > p->max_v) {
            value = value < p->min_v ? p->min_v : p->max_v;
            *clamped = 1;
        }
        *p->value = *effective = value;
        return RM_RTT_OK;
    }
    return RM_RTT_NOT_FOUND;
}

void rm_rtt_reset_params(rm_rtt_t *ctx)
{
    size_t i;
    for (i = 0; i < ctx->param_count; ++i)
        *ctx->params[i].value = ctx->params[i].baseline_value;
}
