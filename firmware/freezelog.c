/*
 * This file is part of CamLink 4K.
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Freeze records: see freezelog.h.
 */
#ifdef FREEZE_LOG

#include <string.h>

#include "fx3.h"
#include "freezelog.h"
#include "usb_desc.h"

#include <rdb/dma.h>
#include <rdb/uib.h>
#include <rdb/vic.h>

/* Two copies above the firmware (fx3.ld: .bss ends below 0x40070000), in case the boot ROM uses one. */
#ifndef FLOG_COPY_A
#define FLOG_COPY_A 0x40070000UL
#define FLOG_COPY_B 0x40078000UL
#endif

#define FLOG_MAGIC   0x315a5246UL /* "FRZ1" */
#define FLOG_EVENTS  512
#define FLOG_REGS    32
#define FLOG_STREAK  4            /* Unanswered requests in a row. */
#define FLOG_PENDING 100          /* ~3s. */
#define FLOG_HDMI    350          /* ~10s without HDMI 5V. */

struct flog_event {
    uint32_t time;  /* USB3 ITP frame counter. */
    uint32_t loops; /* Main loop iterations.   */
    uint8_t  event;
    uint8_t  reserved;
    uint16_t a;
    uint32_t b;
};

static struct {
    uint32_t magic;
    uint32_t size;
    uint32_t sum;                /* 32-bit sum of everything after this field. */
    uint32_t trigger;
    uint32_t count;              /* Events logged (index of the next one, modulo FLOG_EVENTS). */
    uint32_t statuses;
    uint32_t regs[2][FLOG_REGS]; /* 0: first failed answer, 1: when saved. */
    uint32_t regs_valid;
    struct flog_event events[FLOG_EVENTS];
} log_ __attribute__((aligned(32)));

extern volatile uint32_t main_loops;

static int          dma_streak, status_streak, pending_streak, hdmi_ticks, hdmi_seen;
static int          answer_expected; /* Last request answered, its status stage not seen yet. */
static volatile int trigger;
static int          saved;

void flog(uint8_t event, uint16_t a, uint32_t b)
{
    uint32_t irq = irq_save();
    if (!saved) {
        struct flog_event *e = &log_.events[log_.count++ % FLOG_EVENTS];
        e->time  = reg_read(FX3_PROT_FRAMECNT);
        e->loops = main_loops;
        e->event = event;
        e->a     = a;
        e->b     = b;
    }
    irq_restore(irq);
}

static void flog_regs(int n)
{
    static const uint32_t addrs[FLOG_REGS] = {
        FX3_UIB_INTR, FX3_UIB_INTR_MASK, FX3_PROT_INTR, FX3_PROT_INTR_MASK,
        FX3_PROT_CS, FX3_PROT_FRAMECNT, FX3_LNK_LTSSM_STATE, FX3_LNK_INTR,
        FX3_VIC_INT_ENABLE, FX3_VIC_RAW_STATUS, FX3_DEV_CTRL_INTR, FX3_PROT_EP_INTR,
        FX3_PROT_EPI_CS1 + 0, FX3_PROT_EPI_CS1 + 4, FX3_PROT_EPI_CS1 + 8, FX3_PROT_EPO_CS1 + 0,
        FX3_EEPM_CS, FX3_EEPM_ENDPOINT + 0, FX3_EEPM_ENDPOINT + 4, FX3_EEPM_ENDPOINT + 8,
        DMA_UIB_SCK(0) + FX3_SCK_STATUS,   DMA_UIB_SCK(0) + FX3_SCK_INTR,
        DMA_UIB_SCK(1) + FX3_SCK_STATUS,   DMA_UIB_SCK(1) + FX3_SCK_INTR,
        DMA_UIB_SCK(1) + FX3_SCK_COUNT,    DMA_UIB_SCK(2) + FX3_SCK_STATUS,
        DMA_UIBIN_SCK(0) + FX3_SCK_STATUS, DMA_UIBIN_SCK(0) + FX3_SCK_INTR,
        FX3_IEPM_CS, FX3_PROT_SETUP_DAT + 0, FX3_PROT_SETUP_DAT + 4, FX3_PROT_EPI_CS2 + 4,
    };
    for (int i = 0; i < FLOG_REGS; i++)
        log_.regs[n][i] = reg_read(addrs[i]);
    log_.regs_valid |= 1UL << n;
}

static void flog_trigger(int reason)
{
    if (trigger)
        return;
    flog(FL_TRIGGER, reason, 0);
    trigger = reason;
}

static void flog_failure(void)
{
    if (!(log_.regs_valid & 1))
        flog_regs(0);
}

void flog_setup(uint8_t type, uint8_t request, uint16_t value, uint16_t index, uint16_t length)
{
    (void)length;
    /* The previous answer never got its status stage. Only meaningful once healthy status stages
     * were seen on this unit. */
    if (answer_expected && log_.statuses >= 8) {
        flog_failure();
        if (++status_streak >= FLOG_STREAK)
            flog_trigger(FLT_NO_STATUS);
    }
    answer_expected = 1;
    flog(FL_SETUP, (type << 8) | request, ((uint32_t)index << 16) | value);
}

void flog_ep0_done(int out, int ret)
{
    flog(FL_EP0_DONE, out, ret);
    if (ret >= 0) {
        dma_streak = 0;
        return;
    }
    flog_failure();
    if (++dma_streak >= FLOG_STREAK)
        flog_trigger(FLT_DMA);
}

void flog_stall(void)
{
    answer_expected = 0;
    flog(FL_STALL, 0, 0);
}

void flog_status(void)
{
    log_.statuses++;
    answer_expected = 0;
    status_streak   = 0;
    flog(FL_STATUS, 0, 0);
    /* An isolated failure was not the freeze: take the registers again at the next one. */
    if (!trigger && !dma_streak)
        log_.regs_valid &= ~1UL;
}

void flog_pending(int pending)
{
    if (!pending) {
        pending_streak = 0;
        return;
    }
    if (!pending_streak++) {
        flog_failure();
        flog(FL_PENDING, 0, 0);
    }
    if (pending_streak >= FLOG_PENDING)
        flog_trigger(FLT_PENDING);
}

void flog_request(void)
{
    flog_trigger(FLT_REQUEST);
}

void flog_tick(int hdmi_present, int hdmi_5v)
{
    if (!hdmi_present)
        return;
    if (hdmi_5v) {
        hdmi_seen  = 1;
        hdmi_ticks = 0;
    } else if (hdmi_seen && ++hdmi_ticks >= FLOG_HDMI) {
        flog_trigger(FLT_HDMI);
    }
}

static void flog_copy(uintptr_t dst)
{
    memcpy((void *)dst, &log_, sizeof(log_));
    cache_clean_dcache_range((void *)dst, sizeof(log_));
}

int flog_service(void)
{
    const uint32_t *p = (const uint32_t *)&log_;
    uint32_t irq, sum = 0;
    uint32_t urun = reg_read(FX3_UIB_INTR) & (FX3_UIB_INTR_EPM_URUN | FX3_UIB_INTR_EPM_URUN_TIMEOUT);

    /* Not enabled as interrupts: latched until cleared here. Timeout: the hardware repair failed, the
     * egress buffers are blocked. Saved at once, the events before it are the cause. */
    if (urun && !trigger) {
        flog_failure();
        flog(FL_URUN, (reg_read(FX3_EEPM_CS) & FX3_EEPM_CS_URUN_EP_NUM_MASK) >> FX3_EEPM_CS_URUN_EP_NUM_SHIFT, urun);
        if (urun & FX3_UIB_INTR_EPM_URUN_TIMEOUT)
            flog_trigger(FLT_URUN);
        else
            reg_write(FX3_UIB_INTR, FX3_UIB_INTR_EPM_URUN);
    }
    if (!trigger || saved)
        return saved;
    irq = irq_save();
    flog_regs(1);
    saved        = 1;
    log_.magic   = FLOG_MAGIC;
    log_.size    = sizeof(log_);
    log_.trigger = trigger;
    for (uint32_t i = 3; i < sizeof(log_)/4; i++)
        sum += p[i];
    log_.sum = sum;
    flog_copy(FLOG_COPY_A);
    flog_copy(FLOG_COPY_B);
    irq_restore(irq);
    return 1;
}

#else
typedef int freezelog_unused; /* ISO C: no empty translation unit. */
#endif
