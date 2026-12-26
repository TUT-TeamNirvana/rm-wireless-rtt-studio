#ifndef RM_RTT_INTERNAL_H
#define RM_RTT_INTERNAL_H
#include "rm_rtt_link.h"
int rm_rtt_emit(rm_rtt_t *, uint8_t, uint32_t, size_t);
uint8_t *rm_rtt_manifest_begin(rm_rtt_t *, uint8_t);
void rm_rtt_manifest_end(rm_rtt_t *, uint32_t, uint8_t *);
void rm_rtt_snapshot(rm_rtt_t *, uint32_t);
void rm_rtt_monitor_command(rm_rtt_t *, uint32_t);
#endif
