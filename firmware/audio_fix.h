/* SPDX-License-Identifier: BSD-2-Clause
 * Repair of the right channel's bit 13 (DQ[29], the slowest GPIF line): at full bus speed it is sometimes
 * read as 0. The error is always the same (-8192 on one sample), so it is found from the neighbours. */
#ifndef AUDIO_FIX_H
#define AUDIO_FIX_H
#include <stdint.h>

#define AUDIO_FIX_BIT 0x2000

static inline int32_t audio_fix_abs(int32_t v) { return v < 0 ? -v : v; }

/* w: n stereo samples (L16 | R16 << 16), hist: the 2 right samples before them (kept up to date).
 * The last sample has no right neighbour yet: extrapolated (no added latency). Returns the repairs. */
static inline int audio_fix(volatile uint32_t *w, int n, int32_t *hist, int active)
{
    int fixed = 0;
    int32_t p = hist[0], a = hist[1];
    for (int i = 0; i < n; i++) {
        int32_t v = (int16_t)(w[i] >> 16);
        if (active && !(v & AUDIO_FIX_BIT)) {
            int32_t pred, e0, e1;
            if (i + 1 < n) {
                int32_t c = (int16_t)(w[i + 1] >> 16);
                /* The next sample may have lost it too. */
                if (!(c & AUDIO_FIX_BIT) && audio_fix_abs(c + AUDIO_FIX_BIT - a) < audio_fix_abs(c - a))
                    c += AUDIO_FIX_BIT;
                pred = (a + c) >> 1;
            } else {
                pred = 2*a - p;
            }
            e0 = audio_fix_abs(v - pred);
            e1 = audio_fix_abs(v + AUDIO_FIX_BIT - pred);
            if (e0 > AUDIO_FIX_BIT/2 && 4*e1 < e0) {
                v    |= AUDIO_FIX_BIT;
                w[i] |= (uint32_t)AUDIO_FIX_BIT << 16;
                fixed++;
            }
        }
        p = a;
        a = v;
    }
    hist[0] = p;
    hist[1] = a;
    return fixed;
}
#endif
