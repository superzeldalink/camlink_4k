/*
 * This file is part of CamLink 4K.
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Boot guard: see bootguard.h.
 */

#include <string.h>

#include "fx3.h"
#include "spi_flash.h"
#include "bootguard.h"

/* Looked for by the flash tool: no boot from the flash without the guard. */
static const char marker[] = "CAMLINK-BOOT-GUARD-1";

#ifdef ONE_START
static const char one_start[] = "CAMLINK-ONE-START-1";
#endif

/* Trace ----------------------------------------------------------------------------------------- */

struct boot_trace boot_trace;

#ifndef BOOT_TRACE_PTR
#define BOOT_TRACE_PTR ((struct boot_trace *)BOOT_TRACE_ADDR)
#endif

void boot_trace_save(void)
{
    memcpy(BOOT_TRACE_PTR, &boot_trace, sizeof(boot_trace));
    cache_clean_dcache_range(BOOT_TRACE_PTR, sizeof(boot_trace));
}

void boot_trace_init(void)
{
    struct boot_trace old;
    memcpy(&old, BOOT_TRACE_PTR, sizeof(old));
    memset(&boot_trace, 0, sizeof(boot_trace));
    if (old.magic == BOOT_TRACE_MAGIC) {
        boot_trace.starts    = old.starts;
        boot_trace.prev_step = old.step;
        boot_trace.fiqs      = old.fiqs;
    }
    boot_trace.magic = BOOT_TRACE_MAGIC;
    boot_trace.starts++;
    boot_trace_step(BOOT_ENTER);
}

void boot_trace_step(uint32_t step)
{
    boot_trace.step = step;
    boot_trace_save();
}

/* Starts Log ------------------------------------------------------------------------------------ */

#define LOG_SIZE     SPI_FLASH_BLOCK_SIZE
#define LOG_UNUSED   0xff
#define LOG_STARTED  0x0f
#define LOG_NO_HOST  0x03
#define LOG_GOOD     0x00

static uint32_t log_pos;    /* Byte of this start. */
static uint32_t boot_ticks; /* Time allowed.       */

static uint8_t log_read(uint32_t pos)
{
    uint8_t v;
    spi_flash_read(BOOT_GUARD_LOG + pos, &v, 1);
    return v;
}

static int flash_write(uint32_t addr, const uint8_t *data, uint16_t len)
{
    uint8_t v[2];
    uint32_t irq = irq_save(); /* The flash requests of the host are served in the USB interrupt. */
    spi_flash_program_page(addr, data, len);
    spi_flash_read(addr, v, len);
    irq_restore(irq);
    return memcmp(v, data, len) ? -1 : 0;
}

static int log_write(uint32_t pos, uint8_t value)
{
    return flash_write(BOOT_GUARD_LOG + pos, &value, 1);
}

/* First unused byte: everything before it is used (written in order). */
static uint32_t log_end(void)
{
    uint32_t lo = 0, hi = LOG_SIZE;
    while (lo < hi) {
        uint32_t mid = (lo + hi)/2;
        if (log_read(mid) == LOG_UNUSED)
            hi = mid;
        else
            lo = mid + 1;
    }
    return lo;
}

/* Boot Image ------------------------------------------------------------------------------------ */

static int boot_image_present(void)
{
    uint8_t h[2];
    spi_flash_read(FLASH_FX3_IMAGE, h, 2);
    return h[0] == 'C' && h[1] == 'Y';
}

int boot_image_remove(void)
{
    static const uint8_t zero[2] = {0, 0};
    /* Signature first (<1ms): whatever interrupts the erase, the boot ROM finds no image. */
    for (int i = 0; i < 3 && boot_image_present(); i++)
        flash_write(FLASH_FX3_IMAGE, zero, 2);
    for (int i = 0; i < 3 && boot_image_present(); i++)
        spi_flash_erase_block(FLASH_FX3_IMAGE);
    return boot_image_present() ? -1 : 0;
}

/* Start ----------------------------------------------------------------------------------------- */

uint32_t boot_guard_start(void)
{
    /* Longer and longer: a computer waiting before its USB drivers run must not use up the starts
     * (~16 minutes in all). */
    static const uint16_t seconds[BOOT_GUARD_MAX] = {15, 15, 20, 40, 80, 160, 320, 320};
    uint32_t failed = 0, no_host = 0, n;

    __asm__ __volatile__("" : : "r"(marker)); /* Kept by the linker. */
    boot_ticks = seconds[0]*32768;
    if (!boot_image_present())
        return boot_ticks;
    boot_trace.active = 1;
#ifdef ONE_START
    /* Test build: the image removes itself before anything else, the next start is the USB bootloader. */
    __asm__ __volatile__("" : : "r"(one_start));
    if (!boot_image_remove())
        spi_flash_erase_block(FLASH_FX3_IMAGE);
#endif
    log_pos = log_end();
    while (failed + no_host < BOOT_GUARD_NO_HOST && failed + no_host < log_pos) {
        uint8_t v = log_read(log_pos - 1 - failed - no_host);
        if (v == LOG_GOOD)
            break;
        if (v == LOG_NO_HOST)
            no_host++;
        else
            failed++; /* Also a byte half written by a power cut. */
    }
    boot_trace.failed  = failed;
    boot_trace.no_host = no_host;
    if (failed >= BOOT_GUARD_MAX || failed + no_host >= BOOT_GUARD_NO_HOST) {
        boot_trace_step(BOOT_ERASE);
        if (!boot_image_remove()) {
            log_write(log_pos - 1, LOG_GOOD); /* The next image installed starts from 0. */
            spi_flash_erase_block(FLASH_FX3_IMAGE);
            gctl_hard_reset();
        }
        /* Cannot be removed: run anyway. */
    }
    if (log_pos >= LOG_SIZE || log_write(log_pos, LOG_STARTED)) {
        spi_flash_erase_block(BOOT_GUARD_LOG);
        log_pos = 0;
        log_write(0, LOG_STARTED);
    }
    n = failed < BOOT_GUARD_MAX ? failed : BOOT_GUARD_MAX - 1;
    boot_ticks = seconds[n]*32768;
    return boot_ticks;
}

/* Service --------------------------------------------------------------------------------------- */

/* loops: main loop iterations. */
void boot_guard_service(int configured, int host_seen, int usb_ok, uint32_t loops)
{
    uint32_t units = loops >> BOOT_GUARD_UNIT;
    static uint32_t since;
    static int      done, alone, waiting;

    if (done)
        return;
    if (configured) {
        waiting = 0;
        if (!since || !usb_ok) {
            if (!since)
                boot_trace_step(BOOT_HOST);
            since = units + 1;
            return;
        }
        if (units + 1 - since < BOOT_GUARD_CONFIRM)
            return;
        done = 1;
        if (boot_trace.active)
            log_write(log_pos, LOG_GOOD);
        boot_trace_step(BOOT_CONFIRMED);
        return;
    }
    since = 0;
    if (!boot_trace.active)
        return;
    if (!host_seen) {
        if (!alone && units >= BOOT_GUARD_ALONE) {
            alone = 1;
            log_write(log_pos, LOG_NO_HOST);
            /* A few restarts in case the USB start failed, then wait for a host. */
            if (boot_trace.no_host >= BOOT_GUARD_RETRIES) {
                waiting = 1;
                boot_watchdog_stop();
            }
        }
    } else if (waiting) {
        waiting = 0;
        boot_watchdog_start(boot_ticks);
    }
}
