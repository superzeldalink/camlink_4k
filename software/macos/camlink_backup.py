#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Read-only firmware backup for the 1st gen Elgato Cam Link 4K, on macOS.

macOS port of the `info` and `dump` commands of cl4k-fwtool
(https://github.com/schlarpc/elgato-cam-link-4k-firmware-re, MIT). Linux hidraw
is replaced by IOKit's IOHIDDevice API, called through ctypes: no dependencies.

This tool cannot modify the card's flash: only the reports in `_check_allowed`
can be sent. Flash write (0x04), erase (0x05), I2C write (0x0B) and reset (0x12)
are not implemented.
"""
import argparse, ctypes, ctypes.util, hashlib, os, signal, struct, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fwimage as F

VID, PIDS, USAGE_PAGE = 0x0FD9, (0x0066, 0x0067), 0xFF00

R_MODE, R_FLASH_READ_REQ, R_FLASH_DATA = 0x01, 0x02, 0x03
R_I2C_READ_REQ, R_I2C_DATA = 0x09, 0x0A
VIRT_I2C_ADDR, REG_VERSION = 0x55, 0x02   # firmware's internal register file

INPUT, OUTPUT, FEATURE = 0, 1, 2          # IOHIDReportType
FILL = 0xA5   # pre-fills receive buffers, so an unanswered read is not taken for zeros


class CardError(Exception):
    pass


# ---- macOS transport ---------------------------------------------------------

class MacHID:
    """The card's vendor HID interface, through IOKit."""

    _libs = None

    @classmethod
    def _load(cls):
        if cls._libs:
            return cls._libs
        if sys.platform != "darwin":
            raise CardError("this port is for macOS; on Linux use cl4k-fwtool")
        cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
        io = ctypes.CDLL(ctypes.util.find_library("IOKit"))
        P, L, U32, I32 = ctypes.c_void_p, ctypes.c_long, ctypes.c_uint32, ctypes.c_int32
        for lib, name, res, args in (
            (cf, "CFStringCreateWithCString", P, [P, ctypes.c_char_p, U32]),
            (cf, "CFStringGetCString", ctypes.c_bool, [P, ctypes.c_char_p, L, U32]),
            (cf, "CFNumberGetValue", ctypes.c_bool, [P, L, P]),
            (cf, "CFGetTypeID", ctypes.c_ulong, [P]),
            (cf, "CFStringGetTypeID", ctypes.c_ulong, []),
            (cf, "CFNumberGetTypeID", ctypes.c_ulong, []),
            (cf, "CFSetGetCount", L, [P]),
            (cf, "CFSetGetValues", None, [P, P]),
            (cf, "CFRetain", P, [P]),
            (cf, "CFRelease", None, [P]),
            (io, "IOHIDManagerCreate", P, [P, U32]),
            (io, "IOHIDManagerSetDeviceMatching", None, [P, P]),
            (io, "IOHIDManagerCopyDevices", P, [P]),
            (io, "IOHIDDeviceGetProperty", P, [P, P]),
            (io, "IOHIDDeviceOpen", I32, [P, U32]),
            (io, "IOHIDDeviceClose", I32, [P, U32]),
            (io, "IOHIDDeviceSetReport", I32, [P, U32, L, P, L]),
            (io, "IOHIDDeviceGetReport", I32, [P, U32, L, P, ctypes.POINTER(L)]),
        ):
            fn = getattr(lib, name)
            fn.restype, fn.argtypes = res, args
        cls._libs = cf, io
        return cls._libs

    @classmethod
    def _prop(cls, dev, key):
        cf, io = cls._load()
        k = cf.CFStringCreateWithCString(None, key.encode(), 0x08000100)
        try:
            v = io.IOHIDDeviceGetProperty(dev, k)   # borrowed reference
        finally:
            cf.CFRelease(k)
        if not v:
            return None
        if cf.CFGetTypeID(v) == cf.CFNumberGetTypeID():
            n = ctypes.c_int64()
            return n.value if cf.CFNumberGetValue(v, 4, ctypes.byref(n)) else None
        if cf.CFGetTypeID(v) == cf.CFStringGetTypeID():
            buf = ctypes.create_string_buffer(512)
            return buf.value.decode() if cf.CFStringGetCString(v, buf, 512, 0x08000100) else None
        return None

    @classmethod
    def enumerate(cls):
        """[(retained device, {vid, pid, usage_page, product, serial})] of all HID devices."""
        cf, io = cls._load()
        mgr = io.IOHIDManagerCreate(None, 0)
        if not mgr:
            raise CardError("could not create the macOS HID manager")
        out = []
        try:
            io.IOHIDManagerSetDeviceMatching(mgr, None)
            devs = io.IOHIDManagerCopyDevices(mgr)
            if devs:
                n = cf.CFSetGetCount(devs)
                arr = (ctypes.c_void_p * n)()
                cf.CFSetGetValues(devs, arr)
                for d in arr:
                    cf.CFRetain(d)
                    out.append((d, dict(
                        vid=cls._prop(d, "VendorID"), pid=cls._prop(d, "ProductID"),
                        usage_page=cls._prop(d, "PrimaryUsagePage"),
                        product=cls._prop(d, "Product"), serial=cls._prop(d, "SerialNumber"))))
                cf.CFRelease(devs)
        finally:
            cf.CFRelease(mgr)
        return out

    def __init__(self):
        self.cf, self.io = self._load()
        found = []
        for dev, p in self.enumerate():
            if p["vid"] == VID and p["pid"] in PIDS and p["usage_page"] == USAGE_PAGE:
                found.append((dev, p))
            else:
                self.cf.CFRelease(dev)
        if len(found) != 1:
            for dev, _ in found:
                self.cf.CFRelease(dev)
            raise CardError("more than one Cam Link 4K found: plug in only one" if found else
                            "no 1st gen Cam Link 4K found (USB 0fd9:0066 or 0fd9:0067).\n"
                            "The MK.2 and Rev.3 are different designs and are not supported.")
        self.dev, props = found[0]
        self.serial, self.pid = props["serial"], props["pid"]
        r = self.io.IOHIDDeviceOpen(self.dev, 0)
        if r:
            self.cf.CFRelease(self.dev)
            raise CardError(f"macOS refused to open the card (0x{r & 0xffffffff:08x}); "
                            "quit Elgato apps and try again")

    def set_report(self, kind, rid, data):
        buf = (ctypes.c_uint8 * len(data)).from_buffer_copy(data)
        r = self.io.IOHIDDeviceSetReport(self.dev, kind, rid, buf, len(data))
        if r:
            raise CardError(f"sending report 0x{rid:02x} failed (0x{r & 0xffffffff:08x})")

    def get_report(self, kind, rid, length):
        buf = (ctypes.c_uint8 * length)(*([FILL] * length))
        n = ctypes.c_long(length)
        r = self.io.IOHIDDeviceGetReport(self.dev, kind, rid, buf, ctypes.byref(n))
        if r:
            raise CardError(f"reading report 0x{rid:02x} failed (0x{r & 0xffffffff:08x})")
        return bytes(buf)

    def close(self):
        self.io.IOHIDDeviceClose(self.dev, 0)
        self.cf.CFRelease(self.dev)


# ---- card protocol (read-only subset) ------------------------------------------

def _check_allowed(rid, payload):
    """Refuse everything except mode switching and read requests."""
    ok = (rid == R_MODE and payload in (b"\0", b"\1")
          or rid == R_FLASH_READ_REQ and len(payload) == 4
          or rid == R_I2C_READ_REQ and payload == bytes([VIRT_I2C_ADDR, REG_VERSION, 16]))
    if not ok:
        raise CardError(f"blocked: report 0x{rid:02x} is not a read-only command")


class Card:
    def __init__(self, hid):
        self.hid = hid

    def _set(self, rid, payload, kind=OUTPUT):
        payload = bytes(payload)
        _check_allowed(rid, payload)
        self.hid.set_report(kind, rid, bytes([rid]) + payload)  # card expects the ID in the data

    def versions(self):
        """(MCU version string, FPGA version)."""
        self._set(R_I2C_READ_REQ, [VIRT_I2C_ADDR, REG_VERSION, 16])
        r = self.hid.get_report(INPUT, R_I2C_DATA, 33)          # card omits the ID in replies
        y, m, d, fpga = r[:4]
        if not (4 <= r[32] <= 32 and 1 <= m <= 12 and 1 <= d <= 31 and y < 100):
            raise CardError(f"unexpected version reply: {r.hex(' ')}")
        return f"{y:02d}.{m:02d}.{d:02d}", fpga

    def streaming(self):
        v = self.hid.get_report(FEATURE, R_MODE, 2)[0]
        if v not in (0, 1):
            raise CardError(f"unexpected mode reply 0x{v:02x}")
        return v == 1

    def set_update_mode(self, on):
        """on: pause video so the FX3 can read the flash. off: resume video."""
        self._set(R_MODE, [1 if on else 0], FEATURE)
        time.sleep(0.4)
        if self.streaming() == on:                # reads 1 while streaming
            raise CardError("the card did not change mode")

    def read_page(self, page):
        self._set(R_FLASH_READ_REQ, struct.pack(">HH", page, F.PAGE_SIZE))
        r = self.hid.get_report(INPUT, R_FLASH_DATA, F.PAGE_SIZE + 2)
        got, = struct.unpack_from("<H", r, F.PAGE_SIZE)
        if got != F.PAGE_SIZE:
            raise CardError(f"short flash read at 0x{page * F.PAGE_SIZE:06x} (count {got})")
        return r[:F.PAGE_SIZE]

    def read_flash(self, label):
        pages, out = F.FLASH_SIZE // F.PAGE_SIZE, bytearray()
        for p in range(pages):
            out += self.read_page(p)
            if (p + 1) % 256 == 0:
                print(f"\r  {label}: {100 * (p + 1) // pages:3d}%", end="", flush=True)
        print()
        return bytes(out)


# ---- checks ----------------------------------------------------------------------

def check_dump(data, usb_serial=None):
    """[(ok, message)] for the structures a stock flash must contain."""
    res = [(len(data) == F.FLASH_SIZE, f"size is {len(data)} bytes")]
    if not res[0][0]:
        return res
    mcu = data[:F.MCU_LIMIT]
    try:
        res.append((F.validate_cy_image(mcu)["checksum_ok"], "FX3 firmware checksum"))
        serial = F.find_serial_descriptor(mcu)[1]
        if usb_serial:
            res.append((serial == usb_serial, "serial number in flash matches the USB serial"))
        else:
            res.append((True, "serial number present"))
    except (F.CyImageError, struct.error) as e:
        res.append((False, f"FX3 firmware image: {e}"))
    size, inv = struct.unpack_from("<II", data, F.FPGA_HEADER)
    ok = size ^ inv == 0xFFFFFFFF and 0 < size <= F.FPGA_LIMIT - F.FPGA_OFFSET
    res.append((ok, "FPGA bitstream size header"))
    res.append((data[F.FPGA_OFFSET:].startswith(b"\xff\x00Lattice"), "FPGA bitstream signature"))
    return res


def report(results):
    for ok, msg in results:
        print(f"  [{'ok' if ok else 'FAIL'}] {msg}")
    return all(ok for ok, _ in results)


# ---- commands ----------------------------------------------------------------------

def cmd_info(args, open_hid):
    hid = open_hid()
    try:
        card = Card(hid)
        mcu, fpga = card.versions()
        print(f"USB serial number : {hid.serial}\nUSB ID            : {VID:04x}:{hid.pid:04x}"
              f"{'  (USB 2.0 connection)' if hid.pid == 0x67 else ''}")
        print(f"MCU firmware      : {mcu}\nFPGA version      : {fpga}")
        print(f"mode              : {'normal' if card.streaming() else 'update (video paused)'}")
    finally:
        hid.close()
    return 0


def save_new(path, data):
    """Write to a new file (never overwrites) and read it back."""
    with open(path, "xb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    with open(path, "rb") as fh:
        if fh.read() != data:
            raise CardError(f"{path} does not read back correctly")


def cmd_dump(args, open_hid):
    unverified = args.output + ".unverified"
    for p in (args.output, unverified):
        if os.path.exists(p):
            raise CardError(f"{p} already exists; choose another name")
    folder = os.path.dirname(os.path.abspath(args.output))
    if not os.access(folder, os.W_OK):
        raise CardError(f"cannot write to {folder}")

    hid = open_hid()
    try:
        card = Card(hid)
        mcu, fpga = card.versions()               # proves the protocol works before pausing video
        print(f"card {hid.serial}, MCU {mcu}, FPGA {fpga}")
        print("Video is paused while reading. Leave the card plugged in.")
        try:
            card.set_update_mode(True)
            first, second = card.read_flash("read 1 of 2"), card.read_flash("read 2 of 2")
        finally:
            try:
                card.set_update_mode(False)
            except CardError as e:
                print(f"\nnote: could not resume video ({e}); unplug and replug the card")
        serial = hid.serial
    finally:
        hid.close()

    if first != second:
        n = sum(a != b for a, b in zip(first, second))
        raise CardError(f"the two reads differ in {n} byte(s); nothing was saved. "
                        "Try another port or cable.")
    print("  [ok] both reads are identical")
    good = report(check_dump(first, serial))
    path = args.output if good else unverified
    save_new(path, first)
    print(f"\nsaved {path}\nsha256 {hashlib.sha256(first).hexdigest()}")
    if not good:
        print("WARNING: this does not look like a complete stock flash. "
              "Do not rely on it as a backup.")
        return 1
    print("Keep a second copy somewhere else: it is your way back to stock.")
    return 0


def cmd_check(args, open_hid):
    with open(args.file, "rb") as fh:
        data = fh.read()
    good = report(check_dump(data))
    print(f"sha256 {hashlib.sha256(data).hexdigest()}")
    return 0 if good else 1


def main(argv=None, open_hid=MacHID):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("info", help="show the card's identity").set_defaults(func=cmd_info)
    p = sub.add_parser("dump", help="read the whole flash twice, compare, check and save")
    p.add_argument("output")
    p.set_defaults(func=cmd_dump)
    p = sub.add_parser("check", help="check a saved backup, no card needed")
    p.add_argument("file")
    p.set_defaults(func=cmd_check)
    args = ap.parse_args(argv)

    def stop(*_):
        raise KeyboardInterrupt               # lets `finally` resume video
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    try:
        return args.func(args, open_hid)
    except (CardError, OSError) as e:
        print(f"\nerror: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nstopped; nothing was saved", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
