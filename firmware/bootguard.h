/*
 * This file is part of CamLink 4K.
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Boot guard: a firmware started from the flash that never gets configured by a host must end in the
 * USB bootloader, whatever the reason. The boot ROM only goes there without a valid image, so after
 * BOOT_GUARD_MAX failed starts in a row the firmware erases its own boot block.
 *
 * Starts are counted in the flash (kept across power cycles): one byte per start, only bits going to 0,
 * no erase except when the block is full:
 *   0xff unused, 0x0f started, 0x03 no host seen (charger, computer off), 0x00 configured by a host.
 * No host seen: has its own, higher limit, so that a charger does not remove the firmware while a USB
 * port that never works still ends in the bootloader. By hand: unplugged within ~5s of plugging,
 * BOOT_GUARD_MAX times in a row, then plugged once more.
 * Nothing is written by a firmware loaded to RAM with an empty boot block.
 */
#ifndef BOOTGUARD_H
#define BOOTGUARD_H

#include <stdint.h>

#define BOOT_GUARD_LOG     0x3e0000UL /* Block unused by both firmwares. */
#define BOOT_GUARD_MAX     8          /* Failed starts in a row.                            */
#define BOOT_GUARD_NO_HOST 24         /* Starts in a row without a host (and failed ones).  */
#define BOOT_GUARD_RETRIES 3          /* Restarts without a host, then waits for one.       */
/* Time base: main loop iterations, ~205k/s measured, stopped ~2.4s by the DRAM setup: units of ~0.6s. */
#define BOOT_GUARD_UNIT    17
#define BOOT_GUARD_ALONE   3          /* Units of main loop before a start is "no host".    */
#define BOOT_GUARD_CONFIRM 6          /* Units configured before a start counts as good.    */

/* Above the firmware, readable from the bootloader after a reset (SRAM kept by the boot ROM there,
 * measured with the freeze records, which use the same area in their build). */
#ifdef FREEZE_LOG
#define BOOT_TRACE_ADDR    0x4007f000UL
#else
#define BOOT_TRACE_ADDR    0x40078000UL
#endif
#define BOOT_TRACE_MAGIC   0x31544f42UL /* "BOT1" */

enum { /* Last step reached. */
    BOOT_ENTER = 1, BOOT_TIMER, BOOT_CLOCKS, BOOT_GUARD, BOOT_FPGA, BOOT_USB, BOOT_LOOP, BOOT_HOST, BOOT_CONFIRMED,
    BOOT_ERASE,
};

struct boot_trace {
    uint32_t magic;
    uint32_t starts;     /* Since the power up.                                       */
    uint32_t step;       /* Of this start.                                            */
    uint32_t prev_step;  /* Of the previous one (0: first start since the power up).  */
    uint32_t fiqs;       /* Resets by the boot timer since the power up.              */
    uint32_t failed;     /* Failed starts in a row before this one (flash log).       */
    uint32_t no_host;    /* Starts without a host in a row before this one.           */
    uint32_t active;     /* Started from the flash: starts are counted.               */
    uint32_t timer[6];   /* CS, TIMER0 at entry, CS, TIMER0 when armed, tries, armed. */
};

void     boot_trace_init(void);
void     boot_trace_step(uint32_t step);
void     boot_trace_save(void);
extern struct boot_trace boot_trace;

uint32_t boot_guard_start(void);                     /* Returns the time allowed to get configured (32.768kHz). */
int      boot_image_remove(void);                    /* 0: the boot ROM finds no image any more. */
void     boot_guard_service(int configured, int host_seen, int usb_ok, uint32_t loops); /* Main loop. */

#endif /* BOOTGUARD_H */
