#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Install CamLink 4K firmware on a 1st gen Elgato Cam Link 4K, or restore stock, on macOS.

Nothing is written without --commit. Commands:

  status      which firmware the card is running
  test-write  erase, write and verify one unused flash block, then blank it again
  prepare     stock card: write the new FPGA bitstream, then blank the boot block.
              After a replug the card starts in the FX3 USB bootloader
  try         bootloader: run the new firmware from RAM (nothing is written). Test it
              for as long as you like; a replug returns to the bootloader
  finish      new firmware running from `try`: write it to the boot block
  restore     back to a stock backup, from any of the states above

Why three steps: a valid boot image that does not work over USB would restart forever,
and only a blank or invalid boot block reaches the USB bootloader. So the boot block
stays blank until the new firmware has been seen working on this Mac.

Flash protocol: cl4k-fwtool (MIT, Chaz Schlarp). USB boot and flash layout:
https://github.com/enjoy-digital/camlink_4k (BSD-2-Clause, Florent Kermarrec).
"""
import argparse, contextlib, ctypes, ctypes.util, hashlib, os, signal, struct, subprocess, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import camlink_backup as B
import fwimage as F
from camlink_backup import CardError

PAGE, BLOCK = F.PAGE_SIZE, F.ERASE_BLOCK
BLANK = b"\xff" * BLOCK
SETTINGS_BLOCK = F.SETTINGS // BLOCK        # last video format; the stock firmware maintains it
SCRATCH_BLOCK = 0x3E                        # unused by both firmwares
BOOT_GUARD_MARK = b"CAMLINK-BOOT-GUARD-"
ONE_START_MARK = b"CAMLINK-ONE-START-"
NEW_BIT_HDR, NEW_BIT_END = 0x100000, 0x3E0000   # CamLink 4K bitstream area, blank on stock
NEW_BIT_MAGIC = 0x4B4C434C                  # "LCLK"

R_FLASH_WRITE, R_FLASH_ERASE, R_FLASH_WIP = 0x04, 0x05, 0x06

BOOTLOADER, CAMLINK = (0x04B4, 0x00F3), (0x1209, 0x0001)
FX3_REQ_FW, VREQ_IDENT = 0xA0, 0x00
VREQ_FLASH_READ, VREQ_FLASH_PROGRAM, VREQ_FLASH_ERASE = 0x61, 0x62, 0x63
VREQ_FLASH_STATUS, VREQ_FLASH_RECOVER = 0x64, 0x65

# Release files this was written for (SHA-256 as published by GitHub for tag 2026_10_12).
KNOWN = {
    "f558f6b4cd3e9414831453eb98b9c9a05f4ff9c3afb60a821aae62600cf12ec0": "fx3",
    "16d4992ba33b9856642318f73d2922fbb41332ad30d53291b507090482025d23": "bit",
}


# ---- USB (bootloader and CamLink 4K firmware) -------------------------------------

class DeviceDescriptor(ctypes.Structure):
    _fields_ = [(n, t) for n, t in (
        ("bLength", ctypes.c_uint8), ("bDescriptorType", ctypes.c_uint8),
        ("bcdUSB", ctypes.c_uint16), ("bDeviceClass", ctypes.c_uint8),
        ("bDeviceSubClass", ctypes.c_uint8), ("bDeviceProtocol", ctypes.c_uint8),
        ("bMaxPacketSize0", ctypes.c_uint8), ("idVendor", ctypes.c_uint16),
        ("idProduct", ctypes.c_uint16), ("bcdDevice", ctypes.c_uint16),
        ("iManufacturer", ctypes.c_uint8), ("iProduct", ctypes.c_uint8),
        ("iSerialNumber", ctypes.c_uint8), ("bNumConfigurations", ctypes.c_uint8))]


class UsbDev:
    """An open USB device: control transfers and strings only."""

    def __init__(self, lib, handle, desc):
        self.lib, self.h, self.desc = lib, handle, desc
        self.product, self.serial = self._str(desc.iProduct), self._str(desc.iSerialNumber)

    def _str(self, index):
        if not index:
            return None
        buf = ctypes.create_string_buffer(256)
        n = self.lib.libusb_get_string_descriptor_ascii(self.h, index, buf, 256)
        return buf.raw[:n].decode("ascii", "replace") if n > 0 else None

    def _ctrl(self, kind, req, value, index, buf, length):
        n = self.lib.libusb_control_transfer(self.h, kind, req, value, index, buf, length, 5000)
        if n < 0:
            raise CardError(f"USB request 0x{req:02x} failed "
                            f"({self.lib.libusb_error_name(n).decode()})")
        return n

    def ctrl_out(self, req, value=0, index=0, data=b""):
        buf = (ctypes.c_uint8 * max(len(data), 1)).from_buffer_copy(data or b"\0")
        if self._ctrl(0x40, req, value, index, buf, len(data)) != len(data):
            raise CardError(f"USB request 0x{req:02x} was cut short")

    def ctrl_in(self, req, length, value=0, index=0):
        buf = (ctypes.c_uint8 * length)()
        return bytes(buf[:self._ctrl(0xC0, req, value, index, buf, length)])

    def close(self):
        self.lib.libusb_close(self.h)


class MacEnv:
    """Access to the real card. The tests replace this with a simulation."""

    sleep = staticmethod(time.sleep)
    clock = staticmethod(time.monotonic)

    def __init__(self):
        self.lib = self.ctx = None

    def need_usb(self):
        """Load libusb (needed by every recovery path)."""
        if self.lib:
            return
        paths = ["/opt/homebrew/lib/libusb-1.0.dylib", "/usr/local/lib/libusb-1.0.dylib",
                 ctypes.util.find_library("usb-1.0")]
        lib = None
        for p in filter(None, paths):
            try:
                lib = ctypes.CDLL(p)
                break
            except OSError:
                continue
        if lib is None:
            raise CardError("libusb not found; install it with: brew install libusb")
        P, I = ctypes.c_void_p, ctypes.c_int
        U8, U16 = ctypes.c_uint8, ctypes.c_uint16
        for name, res, args in (
            ("libusb_init", I, [ctypes.POINTER(P)]),
            ("libusb_get_device_list", ctypes.c_ssize_t, [P, ctypes.POINTER(ctypes.POINTER(P))]),
            ("libusb_free_device_list", None, [ctypes.POINTER(P), I]),
            ("libusb_get_device_descriptor", I, [P, ctypes.POINTER(DeviceDescriptor)]),
            ("libusb_open", I, [P, ctypes.POINTER(P)]),
            ("libusb_close", None, [P]),
            ("libusb_error_name", ctypes.c_char_p, [I]),
            ("libusb_get_string_descriptor_ascii", I, [P, U8, P, I]),
            ("libusb_control_transfer", I, [P, U8, U8, U16, U16, P, U16, ctypes.c_uint]),
        ):
            fn = getattr(lib, name)
            fn.restype, fn.argtypes = res, args
        ctx = P()
        if lib.libusb_init(ctypes.byref(ctx)):
            raise CardError("libusb failed to start")
        self.lib, self.ctx = lib, ctx

    def usb(self, ids):
        """Open every device with this (vid, pid)."""
        self.need_usb()
        P = ctypes.c_void_p
        devs, out = ctypes.POINTER(P)(), []
        n = self.lib.libusb_get_device_list(self.ctx, ctypes.byref(devs))
        if n < 0:
            raise CardError("could not list USB devices")
        try:
            for i in range(n):
                d = DeviceDescriptor()
                if self.lib.libusb_get_device_descriptor(devs[i], ctypes.byref(d)):
                    continue
                if (d.idVendor, d.idProduct) != tuple(ids):
                    continue
                h = P()
                r = self.lib.libusb_open(devs[i], ctypes.byref(h))
                if r:
                    for o in out:
                        o.close()
                    raise CardError("could not open the USB device "
                                    f"({self.lib.libusb_error_name(r).decode()})")
                out.append(UsbDev(self.lib, h, d))
        finally:
            self.lib.libusb_free_device_list(devs, 1)
        return out

    def stock_present(self):
        cf, _ = B.MacHID._load()
        found = False
        for dev, p in B.MacHID.enumerate():
            found |= p["vid"] == B.VID and p["pid"] in B.PIDS and p["usage_page"] == B.USAGE_PAGE
            cf.CFRelease(dev)
        return found

    def open_stock(self):
        return B.MacHID()


# ---- card state ---------------------------------------------------------------------

def one_usb(env, ids):
    """The single device with these IDs, or None. CamLink 4K uses a shared test ID, so its
    product string must match too."""
    devs = env.usb(ids)
    if ids == CAMLINK:
        for d in [d for d in devs if d.product != "CamLink 4K"]:
            d.close()
            devs.remove(d)
    if len(devs) > 1:
        for d in devs:
            d.close()
        raise CardError(f"more than one {ids[0]:04x}:{ids[1]:04x} device; unplug the others")
    return devs[0] if devs else None


def find_state(env):
    """'stock', 'camlink', 'bootloader' or None."""
    states = ["stock"] if env.stock_present() else []
    for name, ids in (("camlink", CAMLINK), ("bootloader", BOOTLOADER)):
        d = one_usb(env, ids)
        if d:
            d.close()
            states.append(name)
    if len(states) > 1:
        raise CardError(f"several cards found ({', '.join(states)}); plug in only one")
    return states[0] if states else None


def wait_state(env, want, timeout=30):
    end = env.clock() + timeout
    while True:
        with contextlib.suppress(CardError):    # devices come and go while re-enumerating
            if find_state(env) == want:
                env.sleep(1)
                return
        if env.clock() > end:
            raise CardError(f"the card did not come back as '{want}'. Unplug it, plug it in "
                            "again and run this command again.")
        env.sleep(0.5)


# ---- flash writing ----------------------------------------------------------------------

class BlockWriter:
    """Block writes on top of erase/program/read_block, restricted to `self.blocks`."""

    def _check(self, block):
        if block not in self.blocks:
            raise CardError(f"blocked: flash block 0x{block:02x} is not part of the plan")

    def write_block(self, block, want, hold_first, tries=3):
        """Erase, program and verify a block. With hold_first, its first page is programmed
        only after the rest has been verified: that page makes the contents valid."""
        first = block * BLOCK // PAGE
        for attempt in range(1, tries + 1):
            try:
                self.erase(block)
                for i in range(BLOCK // PAGE):
                    data = want[i * PAGE:(i + 1) * PAGE]
                    if data != b"\xff" * PAGE and not (hold_first and i == 0):
                        self.program(first + i, data)
                body = want if not hold_first else b"\xff" * PAGE + want[PAGE:]
                if self.read_block(block) != body:
                    raise CardError("read-back does not match")
                if hold_first:
                    self.program(first, want[:PAGE])
                    if self.read_block(block) != want:
                        raise CardError("read-back does not match")
                return
            except CardError as e:
                if attempt == tries:
                    raise CardError(f"block 0x{block * BLOCK:06x}: {e}") from None
                print(f"\n  block 0x{block * BLOCK:06x}: {e}; trying again")

class WritableCard(BlockWriter, B.Card):
    """The stock firmware's vendor HID interface, with erase and program."""

    def __init__(self, hid, blocks, env):
        super().__init__(hid)
        self.blocks, self.env = frozenset(blocks), env

    def _wait(self, timeout=5):
        end = self.env.clock() + timeout
        while True:
            v = self.hid.get_report(B.INPUT, R_FLASH_WIP, 2)[0]
            if v == 0xFF:
                raise CardError("the flash did not respond")
            if not v & 1:
                return
            if self.env.clock() > end:
                raise CardError("the flash stayed busy")
            self.env.sleep(0.002)

    def _write(self, rid, block, payload):
        self._check(block)
        self.hid.set_report(B.OUTPUT, rid, bytes([rid]) + payload)
        self._wait()

    def erase(self, block):
        self._write(R_FLASH_ERASE, block, bytes([block]))

    def program(self, page, data):
        assert len(data) == PAGE
        self._write(R_FLASH_WRITE, page * PAGE // BLOCK, struct.pack(">HH", page, PAGE) + data)

    def read_block(self, block):
        first = block * BLOCK // PAGE
        return b"".join(self.read_page(first + i) for i in range(BLOCK // PAGE))


class CamlinkCard(BlockWriter):
    """The CamLink 4K firmware's USB vendor requests."""

    def __init__(self, dev, blocks, env):
        self.dev, self.blocks, self.env = dev, frozenset(blocks), env

    def _addr(self, a):
        return dict(value=a & 0xFFFF, index=a >> 16)

    def erase(self, block):
        self._check(block)
        self.dev.ctrl_out(VREQ_FLASH_ERASE, **self._addr(block * BLOCK))
        end = self.env.clock() + 5
        while self.dev.ctrl_in(VREQ_FLASH_STATUS, 1) != b"\0":
            if self.env.clock() > end:
                raise CardError("the flash stayed busy")
            self.env.sleep(0.02)

    def program(self, page, data):
        assert len(data) == PAGE
        self._check(page * PAGE // BLOCK)
        self.dev.ctrl_out(VREQ_FLASH_PROGRAM, data=data, **self._addr(page * PAGE))

    def read_block(self, block):
        out = bytearray()
        for a in range(block * BLOCK, (block + 1) * BLOCK, 4096):
            d = self.dev.ctrl_in(VREQ_FLASH_READ, 4096, **self._addr(a))
            if len(d) != 4096:
                raise CardError(f"short flash read at 0x{a:06x}")
            out += d
        return bytes(out)


def block_of(flash, b):
    return flash[b * BLOCK:(b + 1) * BLOCK]


def differing(a, b):
    """Blocks to rewrite, without the settings block the firmware maintains itself."""
    return [i for i in range(F.FLASH_SIZE // BLOCK)
            if i != SETTINGS_BLOCK and block_of(a, i) != block_of(b, i)]


@contextlib.contextmanager
def uninterrupted():
    """Ignore Ctrl-C and keep the Mac awake while the flash is being written."""
    # Started before the signals are ignored: a child process inherits ignored signals.
    awake = None
    with contextlib.suppress(OSError):
        awake = subprocess.Popen(["/usr/bin/caffeinate", "-ims", "-w", str(os.getpid())],
                                 start_new_session=True)
    sigs = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    old = [signal.signal(s, signal.SIG_IGN) for s in sigs]
    try:
        yield
    finally:
        for s, h in zip(sigs, old):
            signal.signal(s, h)
        if awake:
            awake.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):    # never hold up the card
                awake.wait(timeout=2)


@contextlib.contextmanager
def update_mode(card):
    try:
        card.set_update_mode(True)
        yield
    finally:
        try:
            card.set_update_mode(False)
        except CardError as e:
            print(f"\nnote: could not resume video ({e})")


def write_stage(card, name, target, blocks, hold):
    """Write blocks from the highest down, so the one holding page `hold` comes last."""
    for n, b in enumerate(sorted(blocks, reverse=True), 1):
        print(f"\r  {name}: block {n}/{len(blocks)} (0x{b * BLOCK:06x})", end="", flush=True)
        card.write_block(b, block_of(target, b), hold_first=(b * BLOCK == hold))
    print("  verified")


# ---- input files ------------------------------------------------------------------------

def read_file(path):
    with open(path, "rb") as fh:
        return fh.read()


def load_backup(path):
    data = read_file(path)
    print(f"backup {path}")
    if not B.report(B.check_dump(data)):
        raise CardError("this is not a complete stock backup")
    return data, F.find_serial_descriptor(data[:F.MCU_LIMIT])[1]


def stock_image(backup):
    """The stock FX3 boot image inside a backup."""
    return backup[:F.validate_cy_image(backup[:F.MCU_LIMIT])["image_len"]]


def load_release(path, kind, allow_unknown):
    data = read_file(path)
    digest = hashlib.sha256(data).hexdigest()
    known = KNOWN.get(digest) == kind
    print(f"{kind:3s} {path}: {len(data)} bytes, "
          f"{'matches release 2026_10_12' if known else 'NOT a known release file'}")
    if not known and not allow_unknown:
        raise CardError(f"{path} is not the 2026_10_12 release file (sha256 {digest})")
    return data


def check_fx3(img):
    try:
        info = F.validate_cy_image(img)
        F.find_serial_descriptor(img)
    except (F.CyImageError, struct.error) as e:
        raise CardError(f"FX3 image: {e}") from None
    if not info["checksum_ok"] or img[3] != 0xB0 or info["image_len"] != len(img):
        raise CardError("FX3 image is damaged")
    if len(img) > BLOCK:
        raise CardError("FX3 image does not fit in the first flash block")


def check_guard(img):
    """Permanent install only: a firmware in the boot block that never gets USB working would keep the
    card out of the bootloader for good, unless it removes itself (firmware/bootguard.h)."""
    if BOOT_GUARD_MARK not in img:
        raise CardError("this firmware has no boot guard: if it failed to start from the flash, the card "
                        "could not be recovered over USB. Not installing it (`try` still works)")


def check_bitstream(bit):
    head = bit[:4096]
    if b"\xff\xff\xbd\xb3" not in head:
        raise CardError("FPGA bitstream has no ECP5 preamble")
    if bytes.fromhex("e200000041111043") not in head:
        raise CardError("FPGA bitstream is not for this card's FPGA (LFE5U-25F)")
    if NEW_BIT_HDR + PAGE + len(bit) > NEW_BIT_END:
        raise CardError("FPGA bitstream is too large")


def overlay(flash, offset, blob):
    """Copy of flash with blob at a block boundary; the rest of its last block is blank."""
    end = -(-(offset + len(blob)) // BLOCK) * BLOCK
    return flash[:offset] + blob.ljust(end - offset, b"\xff") + flash[end:]


# ---- commands ---------------------------------------------------------------------------

def read_ident(dev):
    return dev.ctrl_in(VREQ_IDENT, 64).split(b"\0")[0].decode("ascii", "replace")


def cmd_status(args, env):
    state = find_state(env)
    print({"stock": "stock Elgato firmware", "camlink": "CamLink 4K firmware",
           "bootloader": "FX3 USB bootloader (no valid firmware in flash)",
           None: "no card found"}[state])
    if state == "camlink":
        d = one_usb(env, CAMLINK)
        try:
            print(f"{read_ident(d)}\nserial {d.serial}")
        finally:
            d.close()
    return 0 if state else 1


def need_stock(env):
    state = find_state(env)
    if state != "stock":
        raise CardError(f"this needs a card running stock firmware (found: {state or 'none'})")


def dry_run():
    print("\nDRY RUN: nothing was written. Add --commit to write.")
    return 0


def test_scratch(card, commit):
    if card.read_block(SCRATCH_BLOCK) != BLANK:
        raise CardError("the test block is not blank; leaving it alone")
    print(f"test block 0x{SCRATCH_BLOCK * BLOCK:06x} is blank and unused")
    if not commit:
        return dry_run()
    pattern = b"".join(hashlib.sha256(struct.pack("<I", i)).digest() for i in range(BLOCK // 32))
    with uninterrupted():
        try:
            card.write_block(SCRATCH_BLOCK, pattern, hold_first=True)
            print("  pattern written and verified")
        finally:
            card.write_block(SCRATCH_BLOCK, BLANK, hold_first=False)
            print("  block blank again")
    return None


def cmd_test_write(args, env):
    env.need_usb()
    if find_state(env) == "camlink":    # the new firmware's own flash code, used by its boot guard
        d = one_usb(env, CAMLINK)
        try:
            done = test_scratch(CamlinkCard(d, [SCRATCH_BLOCK] if args.commit else [], env), args.commit)
        finally:
            d.close()
        if done is None:
            print("\nWriting flash through the new firmware works.")
        return 0
    need_stock(env)
    hid = env.open_stock()
    try:
        card = WritableCard(hid, [SCRATCH_BLOCK] if args.commit else [], env)
        card.versions()
        with update_mode(card):
            if test_scratch(card, args.commit) is not None:
                return 0
    finally:
        hid.close()
    print("\nWriting flash from this Mac works.")
    return 0


def load_target(args):
    """(backup, serial, personalised FX3 image, backup with the new bitstream, its blocks)."""
    backup, serial = load_backup(args.backup)
    fx3 = load_release(args.fx3, "fx3", args.allow_unknown_images)
    bit = load_release(args.bit, "bit", args.allow_unknown_images)
    check_fx3(fx3)
    check_bitstream(bit)
    header = struct.pack("<III", len(bit), ~len(bit) & 0xFFFFFFFF, NEW_BIT_MAGIC)
    with_bit = overlay(backup, NEW_BIT_HDR, header.ljust(PAGE, b"\xff") + bit)
    return backup, serial, F.personalise(fx3, serial), with_bit, differing(backup, with_bit)


def cmd_prepare(args, env):
    env.need_usb()                  # every later step and every recovery needs it
    backup, serial, _, with_bit, bit_blocks = load_target(args)
    need_stock(env)
    hid = env.open_stock()
    try:
        if hid.serial != serial:
            raise CardError(f"the backup is from card {serial}, but this card is {hid.serial}")
        card = WritableCard(hid, bit_blocks + [0] if args.commit else [], env)
        card.versions()
        print("\nchecking that the card still matches the backup")
        with update_mode(card):
            live = card.read_flash("reading")
            # An interrupted earlier run leaves only new-bitstream blocks changed.
            if set(differing(live, backup)) - set(bit_blocks):
                raise CardError("the card's flash does not match the backup. If an earlier "
                                "attempt was interrupted, run `restore` first.")
            print(f"plan for card {serial}: write the FPGA bitstream ({len(bit_blocks)} blocks at "
                  f"0x{NEW_BIT_HDR:06x}), then blank the boot block (0x000000)")
            if not args.commit:
                return dry_run()
            print("\nWriting. Do not unplug the card or close the lid.")
            with uninterrupted():
                todo = [b for b in differing(live, with_bit) if b in bit_blocks]
                try:
                    write_stage(card, "FPGA bitstream", with_bit, todo, NEW_BIT_HDR)
                except CardError as e:
                    raise CardError(f"{e}\nThe boot block was not touched: "
                                    "the card is still stock.") from None
                try:
                    card.write_block(0, BLANK, hold_first=False)
                except CardError as e:
                    raise CardError(f"{e}\nLeave the card plugged in and run `restore` with "
                                    "your backup.") from None
                print("  boot block: blank")
    finally:
        hid.close()
    print("\nPrepared. Unplug the card, wait a few seconds, plug it in again, then run `try`.")
    return 0


def cmd_try(args, env):
    env.need_usb()
    _, serial, image, _, _ = load_target(args)
    state = find_state(env)
    if state != "bootloader":
        raise CardError(f"`try` needs the card in the USB bootloader (found: {state or 'none'})")
    d = one_usb(env, BOOTLOADER)
    try:
        ram_load(d, image)
    finally:
        d.close()
    print("\nstarted from RAM; waiting for it to appear")
    wait_state(env, "camlink")
    d = one_usb(env, CAMLINK)
    try:
        ident = read_ident(d)
        if d.serial != serial:
            raise CardError(f"unexpected serial {d.serial}")
    finally:
        d.close()
    print(f"{ident}\n\nRunning from RAM; the flash was not written. Test video and audio in your "
          "apps now.\nIf it works, run `finish`. If not, replug the card and run `restore`.")
    return 0


def cmd_finish(args, env):
    env.need_usb()
    _, serial, image, with_bit, bit_blocks = load_target(args)
    check_guard(image)
    state = find_state(env)
    if state != "camlink":
        raise CardError(f"`finish` needs the new firmware running, from `try` "
                        f"(found: {state or 'none'})")
    d = one_usb(env, CAMLINK)
    try:
        if d.serial != serial:
            raise CardError(f"the backup is from card {serial}, but this card is {d.serial}")
        card = CamlinkCard(d, [0] if args.commit else [], env)
        for b in bit_blocks:
            if card.read_block(b) != block_of(with_bit, b):
                raise CardError("the FPGA bitstream in flash is not the expected one")
        boot = image.ljust(BLOCK, b"\xff")
        now = card.read_block(0)
        if now == boot:
            print("the boot block is already written")
            return 0
        if now[:PAGE] != b"\xff" * PAGE:
            raise CardError("the boot block holds something else; run `restore` first")
        print("\nplan: write the boot firmware (1 block at 0x000000)")
        if ONE_START_MARK in image:
            print("  one-start test firmware: starts from the flash once, then is gone")
        if not args.commit:
            return dry_run()
        with uninterrupted():
            try:
                card.write_block(0, boot, hold_first=True)
            except CardError as e:
                raise CardError(f"{e}\nReplug the card, then run `status`, and `try` or "
                                "`restore` from there.") from None
        print("  boot firmware: verified")
    finally:
        d.close()
    print("\nInstalled. Unplug the card, wait a few seconds, plug it in again, then run `status`.")
    return 0


def ram_load(dev, image):
    """Start an FX3 image from RAM through the boot ROM. Does not touch the flash."""
    sections, entry, _ = F.parse_cy_image(image)
    for addr, off, size in sections:
        for i in range(0, size, 2048):
            a = addr + i
            dev.ctrl_out(FX3_REQ_FW, a & 0xFFFF, a >> 16, image[off + i:off + min(i + 2048, size)])
    with contextlib.suppress(CardError):        # the card disconnects as it starts
        dev.ctrl_out(FX3_REQ_FW, entry & 0xFFFF, entry >> 16)


def cmd_restore(args, env):
    env.need_usb()
    backup, serial = load_backup(args.backup)
    state = find_state(env)
    if state is None:
        raise CardError("no card found")
    print(f"\ncard state: {state}")

    if state == "camlink":
        d = one_usb(env, CAMLINK)
        try:
            if d.serial != serial and not args.ignore_serial:
                raise CardError(f"the backup is from card {serial}, but this card reports "
                                f"{d.serial} (--ignore-serial to continue anyway)")
            print("plan: erase the CamLink 4K boot firmware, start stock firmware from the "
                  "backup in RAM, restore the flash")
            if not args.commit:
                return dry_run()
            d.ctrl_out(VREQ_FLASH_RECOVER)
        finally:
            d.close()
        print("waiting for the USB bootloader")
        wait_state(env, "bootloader")
        state = "bootloader"

    if state == "bootloader":
        if not args.commit:
            print("plan: start stock firmware from the backup in RAM, restore the flash")
            return dry_run()
        d = one_usb(env, BOOTLOADER)
        if d is None:
            raise CardError("the bootloader disappeared; replug the card and try again")
        print("starting stock firmware in RAM")
        try:
            ram_load(d, stock_image(backup))
        finally:
            d.close()
        wait_state(env, "stock")

    hid = env.open_stock()
    try:
        if hid.serial != serial:
            raise CardError(f"the backup is from card {serial}, but this card is {hid.serial}")
        reader = B.Card(hid)
        reader.versions()
        with update_mode(reader):
            todo = differing(reader.read_flash("reading"), backup)
            if not todo:
                print("the card already matches the backup")
                return 0
            print(f"plan: rewrite {len(todo)} block(s): "
                  + ", ".join(f"0x{b * BLOCK:06x}" for b in todo))
            if not args.commit:
                return dry_run()
            print("\nWriting. Do not unplug the card or close the lid.")
            with uninterrupted():
                try:
                    write_stage(WritableCard(hid, todo, env), "stock flash", backup, todo, 0)
                    if differing(reader.read_flash("final check"), backup):
                        raise CardError("final check failed")
                except CardError as e:
                    raise CardError(f"{e}\nLeave the card plugged in and run `restore` "
                                    "again.") from None
    finally:
        hid.close()
    print("\nStock firmware restored. Unplug the card and plug it in again.")
    return 0


def main(argv=None, env=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status").set_defaults(func=cmd_status)
    commit = dict(action="store_true", help="really write; without it this is a dry run")
    p = sub.add_parser("test-write")
    p.add_argument("--commit", **commit)
    p.set_defaults(func=cmd_test_write)
    for name, func in (("prepare", cmd_prepare), ("try", cmd_try), ("finish", cmd_finish)):
        p = sub.add_parser(name)
        p.add_argument("--backup", required=True, help="stock backup made by camlink_backup.py")
        p.add_argument("--fx3", required=True, help="fx3.img from the release")
        p.add_argument("--bit", required=True, help="camlink_4k.bit from the release")
        p.add_argument("--allow-unknown-images", action="store_true",
                       help="accept files other than release 2026_10_12")
        if name != "try":
            p.add_argument("--commit", **commit)
        p.set_defaults(func=func)
    p = sub.add_parser("restore")
    p.add_argument("--backup", required=True)
    p.add_argument("--ignore-serial", action="store_true")
    p.add_argument("--commit", **commit)
    p.set_defaults(func=cmd_restore)
    args = ap.parse_args(argv)
    try:
        return args.func(args, env or MacEnv())
    except (CardError, OSError) as e:
        print(f"\nerror: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nstopped before writing anything further", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
