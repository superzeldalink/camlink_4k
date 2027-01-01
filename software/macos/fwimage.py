#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Cam Link 4K firmware image handling: parse, personalise, and lay out."""
import re, struct

# flash layout (4 MiB SPI NOR)
MCU_OFFSET   = 0x000000
MCU_LIMIT    = 0x040000
FPGA_HEADER  = 0x040000          # [u32 size][u32 ~size]
FPGA_OFFSET  = 0x040100
FPGA_LIMIT   = 0x3F0000
SETTINGS     = 0x3F0000
FLASH_SIZE   = 0x400000
ERASE_BLOCK  = 0x10000
PAGE_SIZE    = 0x100

SERIAL_LEN = 13


class CyImageError(Exception):
    pass


def parse_cy_image(img):
    """Parse a Cypress FX3 'CY' boot image. Returns (sections, entry, csum_off)."""
    if img[0:2] != b"CY":
        raise CyImageError("missing 'CY' signature")
    off, secs = 4, []
    while True:
        if off + 8 > len(img):
            raise CyImageError("truncated section table")
        nlen, addr = struct.unpack_from("<II", img, off)
        off += 8
        if nlen == 0:
            return secs, addr, off
        secs.append((addr, off, nlen * 4))
        off += nlen * 4


def cy_checksum(img):
    """Sum of every section data dword, mod 2**32 -- the format's only check."""
    secs, _entry, csum_off = parse_cy_image(img)
    total = 0
    for _addr, off, size in secs:
        total += sum(struct.unpack_from("<%dI" % (size // 4), img, off))
    return total & 0xFFFFFFFF, csum_off


def validate_cy_image(img):
    calc, off = cy_checksum(img)
    stored = struct.unpack_from("<I", img, off)[0]
    secs, entry, _ = parse_cy_image(img)
    return {
        "sections": secs,
        "entry": entry,
        "checksum_stored": stored,
        "checksum_computed": calc,
        "checksum_ok": calc == stored,
        "image_len": off + 4,
    }


def find_serial_descriptor(img):
    """Offset of the USB serial-number string descriptor inside a CY image.

    Layout: 0x1C 0x03 followed by 13 alphanumeric UTF-16LE code units.
    """
    hits = []
    for m in re.finditer(rb"\x1c\x03", img):
        o = m.start()
        raw = img[o + 2:o + 2 + SERIAL_LEN * 2]
        if len(raw) < SERIAL_LEN * 2:
            continue
        if all(raw[i + 1] == 0 and chr(raw[i]).isalnum()
               for i in range(0, SERIAL_LEN * 2, 2)):
            hits.append((o, raw.decode("utf-16le")))
    if len(hits) != 1:
        raise CyImageError(f"expected exactly one serial descriptor, found {len(hits)}")
    return hits[0]


def personalise(img, serial):
    """Return a copy of `img` carrying `serial`, with the checksum repaired.

    The serial number is stored only inside the MCU image, so flashing a stock
    file verbatim would replace a unit's identity with the vendor placeholder.
    """
    if len(serial) != SERIAL_LEN or not serial.isalnum():
        raise CyImageError(f"serial must be {SERIAL_LEN} alphanumeric characters")
    off, _old = find_serial_descriptor(img)
    out = bytearray(img)
    out[off + 2:off + 2 + SERIAL_LEN * 2] = serial.encode("utf-16le")
    calc, csum_off = cy_checksum(bytes(out))
    struct.pack_into("<I", out, csum_off, calc)
    return bytes(out)


def fpga_header(size):
    """The 256-byte descriptor page that precedes the FPGA bitstream."""
    return struct.pack("<II", size, (~size) & 0xFFFFFFFF) + b"\xff" * 248


def build_flash_layout(mcu=None, fpga=None):
    """Return [(offset, bytes)] regions for the parts supplied."""
    out = []
    if mcu is not None:
        if len(mcu) > MCU_LIMIT:
            raise CyImageError("MCU image exceeds its flash region")
        out.append((MCU_OFFSET, mcu))
    if fpga is not None:
        if FPGA_OFFSET + len(fpga) > FPGA_LIMIT:
            raise CyImageError("FPGA bitstream exceeds its flash region")
        out.append((FPGA_HEADER, fpga_header(len(fpga))))
        out.append((FPGA_OFFSET, fpga))
    return out
