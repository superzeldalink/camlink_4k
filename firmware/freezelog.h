/*
 * This file is part of CamLink 4K.
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Freeze records (diagnostic builds, `make FREEZE_LOG=1`): events and USB registers, copied to the
 * top of the SRAM when the control endpoint stops answering. The FX3 then reboots to its USB
 * bootloader, which can read the SRAM back (diagnostics/freeze_read.py). Records only: nothing here
 * tries to repair the USB state.
 */
#ifndef FREEZELOG_H
#define FREEZELOG_H

#include <stdint.h>

enum {
    FL_SETUP = 1,    /* a: type << 8 | request, b: index << 16 | value.                   */
    FL_EP0_DONE,     /* a: 0 in, 1 out, b: DMA result (0, -1 error, -2 timeout).          */
    FL_STALL,        /* EP0 stalled (normal answer to unsupported requests).              */
    FL_STATUS,       /* Status stage done.                                                */
    FL_LINK,         /* b: link interrupt bits.                                           */
    FL_BUS_RESET,
    FL_RESET_EP,     /* a: ep, b: 0 start, 1 end (CLEAR_FEATURE, USB interrupt).          */
    FL_FLUSH,        /* a: ep, b: EEPM_ENDPOINT before the flush.                         */
    FL_FLUSHED,      /* a: ep, b: EEPM_ENDPOINT after.                                    */
    FL_THREAD,       /* a: thread << 8 | enable, b: 0 start, 1 end (main loop).           */
    FL_ABORTED,      /* a: thread, b: UIB socket status after the abort.                  */
    FL_APPLY,        /* a: video_changed << 8 | audio_changed, b: 0 start, 1 end.         */
    FL_GPIF,         /* a: video << 8 | audio, b: 1 full start, 0 full stop.              */
    FL_COMMIT,       /* a: frame index, b: frame interval.                                */
    FL_PENDING,      /* Setup event raised at two polls in a row.                         */
    FL_PAUSE,        /* a: ep, b: 1 paused, 0 resumed.                                    */
    FL_URUN,         /* Egress underrun, a: endpoint, b: UIB_INTR.                        */
    FL_TRIGGER,      /* a: FLT_*.                                                         */
};

enum { FLT_DMA = 1, FLT_NO_STATUS, FLT_PENDING, FLT_HDMI, FLT_REQUEST, FLT_URUN };

#ifdef FREEZE_LOG
void flog(uint8_t event, uint16_t a, uint32_t b);
void flog_setup(uint8_t type, uint8_t request, uint16_t value, uint16_t index, uint16_t length);
void flog_ep0_done(int out, int ret);
void flog_stall(void);
void flog_status(void);
void flog_pending(int pending);
void flog_request(void);
void flog_tick(int hdmi_present, int hdmi_5v); /* ~35 times/s, main loop. */
int  flog_service(void);                       /* Main loop: 1 once the records are saved. */
#else
#define flog(event, a, b)          ((void)0)
#define flog_setup(t, r, v, i, l)  ((void)0)
#define flog_ep0_done(out, ret)    ((void)0)
#define flog_stall()               ((void)0)
#define flog_status()              ((void)0)
#endif

#endif /* FREEZELOG_H */
