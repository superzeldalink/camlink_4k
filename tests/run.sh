#!/bin/bash
# Host tests (no card, no ARM compiler). Original sources first: the memory and audio tests must fail there.
cd "$(dirname "$0")/../firmware" || exit 1
BASE=55bfabaa7b91cf3711f4d1e3da575b1039ead907 # Upstream, before these changes.
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT; bad=0
cp -R . "$T/orig"; for f in sdram.c it6802.c; do git show $BASE:firmware/$f > "$T/orig/$f"; done
cc_() { clang -std=gnu11 -w -g -O1 -fsanitize=address,undefined -DGPIF_DMA_BUF_SIZE=32768 "$@"; }
for t in sdram audio; do
  cc_ -I"$T/orig" ../tests/test_$t.c -o "$T/o" && { echo "original $t:"; "$T/o" && { echo "UNEXPECTED PASS"; bad=1; }; }
  cc_ -I. ../tests/test_$t.c -o "$T/n" && { echo "fixed $t:"; "$T/n"; } || { echo "FAILED"; bad=1; }
done
cc_ -I. ../tests/test_video.c usb_desc.c -o "$T/v" && "$T/v" "$T/hs" "$T/ss" || { echo "FAILED video"; bad=1; }
mkdir "$T/h"; cp -R . "$T/h/"; for f in usb.c gpif.c fx3.h; do git show $BASE:firmware/$f > "$T/h/$f"; done
for w in original fixed; do
  d="$T/h"; [ $w = fixed ] && d="$PWD"; mkdir "$T/s_$w"; python3 ../tests/switch_src.py "$d" > "$T/s_$w/switch_src.inc"
  clang -std=gnu11 -w -g -fsanitize=address -DGPIF_DMA_BUF_SIZE=32768 -I"$T/s_$w" -I"$d" ../tests/test_switch.c -o "$T/s_$w/sw" || { echo "FAILED to build switch $w"; bad=1; continue; }
  [ $w = fixed ] && { clang -std=gnu11 -w -g -fsanitize=address -DGPIF_DMA_BUF_SIZE=32768 -I"$T/s_$w" -I"$d" ../tests/test_clock.c -o "$T/s_$w/ck" && "$T/s_$w/ck" || { echo "FAILED clock"; bad=1; }; }
  echo "$w switch:"; "$T/s_$w/sw"; r=$?; [ $w = original ] && [ $r = 0 ] && { echo "UNEXPECTED PASS"; bad=1; }; [ $w = fixed ] && [ $r != 0 ] && { echo "FAILED"; bad=1; }
done
python3 ../tests/switch_src.py "$PWD" | python3 ../tests/ring_src.py "$PWD" > "$T/switch_src.inc.h"
clang -std=gnu11 -w -g -O1 -fsanitize=address,undefined -DGPIF_DMA_BUF_SIZE=32768 -I"$T" -I. ../tests/test_audio_ring.c -lm -o "$T/ar" && { echo "audio repair:"; "$T/ar"; } || { echo "FAILED audio repair"; bad=1; }
cc_ -DFREEZE_LOG -I. ../tests/test_freezelog.c -o "$T/f" && "$T/f" "$T/fz.bin" || { echo "FAILED freeze records"; bad=1; }
cc_ -I. ../tests/test_rate.c -o "$T/rate" && { echo "frame rate changes:"; "$T/rate"; } || { echo "FAILED frame rate changes"; bad=1; }
cc_ -I. ../tests/test_onestart.c -o "$T/one" && { echo "one-start build:"; "$T/one"; } || { echo "FAILED one-start build"; bad=1; }
cc_ -I. ../tests/test_bootguard.c -o "$T/bg" && { echo "boot guard:"; "$T/bg"; } || { echo "FAILED boot guard"; bad=1; }
for w in original fixed; do
  mkdir "$T/bt_$w"; if [ $w = original ]; then git show $BASE:firmware/fx3.c; else cat fx3.c; fi | sed -n -e '/^#define WATCHDOG_CS(/p' -e '/^static .*watchdog_write(/,/^\/\* Caches/p' | sed '$d' > "$T/bt_$w/boottimer.inc"
  v=int; [ $w = original ] && v=void; sed "s/^int  boot_watchdog_start/$v boot_watchdog_start/" fx3.h > "$T/bt_$w/fx3.h"
  cc_ -I"$T/bt_$w" -I. ../tests/test_boottimer.c -o "$T/bt_$w/t" || { echo "FAILED to build timer $w"; bad=1; continue; }
  echo "$w timer:"; "$T/bt_$w/t"; r=$?; [ $w = original ] && [ $r = 0 ] && { echo "UNEXPECTED PASS"; bad=1; }; [ $w = fixed ] && [ $r != 0 ] && { echo "FAILED"; bad=1; }
done
# Order in main(): trace, timer, flash pins, guard, then everything that can hang.
python3 - <<'PY2' || { echo "FAILED start order"; bad=1; }
s=open('main.c').read(); s=s[s.index('int main(void)'):]
o=[s.index(x) for x in ('boot_trace_init();','boot_watchdog_start(10*32768);','spi_flash_init();','boot_guard_start();','boot_watchdog_start(boot_ticks);','i2c_init(','fpga_boot_from_flash();','usb_init(','usb_connect();','for (;;)','boot_guard_service(')]
assert o==sorted(o); print('start order OK')
PY2
python3 - "$T" <<'PY' || bad=1
import sys; sys.path.insert(0,'../software')
import usb_desc_check as u, edid
for f in ('hs','ss'):
    r=u.parse_config(open(sys.argv[1]+'/'+f,'rb').read()); print('USB',f,[(x['w'],x['h'],x['fps']) for x in r['formats'][2]['frames']])
e=edid.generate_edid(); assert len(e)==256 and not sum(e[:128])%256 and not sum(e[128:])%256
def dtd(d): p=int.from_bytes(d[:2],'little')/100; ha=d[2]|(d[4]>>4)<<8; hb=d[3]|(d[4]&15)<<8; va=d[5]|(d[7]>>4)<<8; vb=d[6]|(d[7]&15)<<8; return f'{ha}x{va} {p} MHz {p*1e6/(ha+hb)/(va+vb):.2f} Hz'
x=e[128:]; o=x[2]; print('EDID',[dtd(e[k:k+18]) for k in (54,72)],[dtd(x[k:k+18]) for k in (o,o+18)]); i=4
while i<o: n=x[i]&31; print('  block',x[i]>>5,x[i+1:i+1+n].hex(' ')); i+=n+1
assert i==o
PY
[ $bad = 0 ] && echo "ALL OK" || echo "SOME FAILED"; exit $bad
