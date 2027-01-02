# SPDX-License-Identifier: MIT
"""Simulated card for camlink_flash.py: NOR flash, boot ROM, and all three USB personalities.
No hardware is touched. Set CAMLINK_BACKUP=<file> to use a real stock backup."""
import contextlib, io, os, signal, struct, subprocess, tempfile, time, unittest
from unittest import mock

import camlink_backup as B
import camlink_flash as T
import fwimage as F
from test_camlink_backup import stock_flash

REAL_POPEN = subprocess.Popen
REAL = os.environ.get("CAMLINK_BACKUP")


GUARD = b"CAMLINK-BOOT-GUARD-1\0"


def new_images():
    body = b"\x1c\x03" + ("0" * 13).encode("utf-16le") + b"NEWFW" + GUARD + os.urandom(26000)
    body += bytes(-len(body) % 4)
    img = b"CY\x1c\xb0" + struct.pack("<II", len(body) // 4, 0x40003000) + body
    img += struct.pack("<III", 0, 0x40003000,
                       sum(struct.unpack(f"<{len(body) // 4}I", body)) & 0xFFFFFFFF)
    bit = b"\xff\x00\xff\xff\xff\xbd\xb3" + bytes.fromhex("e200000041111043") + os.urandom(150000)
    return img, bit


class PowerLost(B.CardError):
    pass


class World:
    """One card on one USB port. `cut_at`: unplug at that write operation, halfway through it."""

    def __init__(self, flash, new_works=True):
        self.flash, self.new_works = bytearray(flash), new_works
        self.t = self.ops = 0
        self.cut_at = self.drop = None      # drop(op, addr) -> silently lose that write
        self.wrote = set()
        self.power_cycle()

    # boot ROM
    def power_cycle(self):
        self.alive, self.update = True, False
        img = bytes(self.flash[:F.MCU_LIMIT])
        try:
            info = F.validate_cy_image(img)
            ok = info["checksum_ok"]
        except (F.CyImageError, struct.error):
            ok = False
        self.start(img[:info["image_len"]] if ok else None)

    def start(self, img):
        if img is None:
            self.state, self.serial = "bootloader", None
        else:
            self.serial = F.find_serial_descriptor(img)[1]
            new = b"NEWFW" in img
            self.state = ("camlink" if self.new_works else "hung") if new else "stock"
            if T.ONE_START_MARK in img and self.flash[:2] == b"CY":      # bootguard.c, ONE_START
                self.flash[:T.BLOCK] = T.BLANK
        self.ram = {}

    # flash chip
    def write(self, addr, data):
        """data None: erase the 64 KiB block. Otherwise program one page (can only clear bits)."""
        if not self.alive:
            raise PowerLost("card unplugged")
        self.ops += 1
        self.wrote.add(addr // T.BLOCK)
        n = T.BLOCK if data is None else len(data)
        cut = self.ops == self.cut_at
        if cut:
            n //= 2
        if not (self.drop and self.drop(self.ops, addr)):
            if data is None:
                self.flash[addr:addr + n] = b"\xff" * n
            else:
                assert addr % 256 == 0 and len(data) == 256
                self.flash[addr:addr + n] = bytes(a & b for a, b in
                                                  zip(self.flash[addr:addr + n], data))
        if cut:
            self.alive, self.state = False, None
            raise PowerLost("card unplugged")

    # environment used by the tool
    def sleep(self, s):
        self.t += s

    def clock(self):
        self.t += 0.001
        return self.t

    def need_usb(self):
        pass

    def stock_present(self):
        return self.alive and self.state == "stock"

    def open_stock(self):
        return StockHid(self)

    def usb(self, ids):
        want = {T.CAMLINK: "camlink", T.BOOTLOADER: "bootloader"}[tuple(ids)]
        return [Usb(self)] if self.alive and self.state == want else []


class StockHid:
    pid = 0x66

    def __init__(self, w):
        self.w, self.serial = w, w.serial

    def set_report(self, kind, rid, data):
        w = self.w
        if not w.alive:
            raise PowerLost("card unplugged")
        assert data[0] == rid and w.state == "stock"
        if rid == 0x01:
            w.update = data[1] == 1
        elif rid == 0x09:
            assert data[1:] == b"\x55\x02\x10"
        else:
            assert w.update, "flash command outside update mode"
            if rid == 0x02:
                self.req = struct.unpack(">HH", data[1:])
            elif rid == 0x04:
                page, n = struct.unpack(">HH", data[1:5])
                assert n == 256 and len(data) == 261
                w.write(page * 256, data[5:])
            elif rid == 0x05:
                assert len(data) == 2
                w.write(data[1] << 16, None)
            else:
                raise AssertionError(f"unexpected report 0x{rid:02x}")

    def get_report(self, kind, rid, length):
        w = self.w
        if not w.alive:
            raise PowerLost("card unplugged")
        if rid == 0x01:
            return bytes([0 if w.update else 1, B.FILL])
        if rid == 0x06:
            return bytes([0, B.FILL])
        if rid == 0x0A:
            return b"\x14\x02\x13\x43" + bytes(28) + b"\x10"
        page, n = self.req
        return bytes(w.flash[page * 256:page * 256 + n]) + struct.pack("<H", n)

    def close(self):
        pass


class Usb:
    def __init__(self, w):
        self.w, self.serial = w, w.serial
        self.product = "CamLink 4K" if w.state == "camlink" else "WestBridge"

    def ctrl_out(self, req, value=0, index=0, data=b""):
        w, addr = self.w, index << 16 | value
        if not w.alive:
            raise PowerLost("card unplugged")
        if w.state == "bootloader":
            assert req == 0xA0
            if data:
                w.ram[addr] = bytes(data)
            else:
                w.start(self.rebuild(addr))
                raise B.CardError("disconnected")
        elif req == 0x65:
            w.write(0, None)
            w.power_cycle()
        elif req == 0x63:
            w.write(addr & ~0xFFFF, None)
        elif req == 0x62:
            w.write(addr, data)
        else:
            raise AssertionError(f"unexpected request 0x{req:02x}")

    def rebuild(self, entry):
        """An image equal in content to what was loaded into RAM."""
        out, total = b"CY\x1c\xb0", 0
        for a, d in sorted(self.w.ram.items()):
            out += struct.pack("<II", len(d) // 4, a) + d
            total += sum(struct.unpack(f"<{len(d) // 4}I", d))
        self.w.loaded = b"".join(d for _, d in sorted(self.w.ram.items()))
        return out + struct.pack("<III", 0, entry, total & 0xFFFFFFFF)

    def ctrl_in(self, req, length, value=0, index=0):
        w, addr = self.w, index << 16 | value
        if not w.alive:
            raise PowerLost("card unplugged")
        if req == 0x00:
            return b"CamLink 4K FX3 firmware test\0"
        if req == 0x64:
            return b"\0"
        assert req == 0x61
        return bytes(w.flash[addr:addr + length])

    def close(self):
        pass


class KeepAwake(unittest.TestCase):
    def test_real_helper_stops_and_signals_are_restored(self):
        old = signal.getsignal(signal.SIGINT)
        with mock.patch.object(T.subprocess, "Popen", wraps=T.subprocess.Popen) as popen:
            children = []
            popen.side_effect = lambda *a, **k: children.append(REAL_POPEN(*a, **k)) or children[-1]
            start = time.monotonic()
            with T.uninterrupted():
                self.assertEqual(signal.getsignal(signal.SIGINT), signal.SIG_IGN)
                self.assertIsNone(children[0].poll())
            self.assertLess(time.monotonic() - start, 1.5)
        self.assertIsNotNone(children[0].poll())
        self.assertEqual(signal.getsignal(signal.SIGINT), old)


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.stock = T.read_file(REAL) if REAL else stock_flash()
        cls.fx3, cls.bit = new_images()
        cls.paths = {}
        for k, v in (("backup", cls.stock), ("fx3", cls.fx3), ("bit", cls.bit)):
            cls.paths[k] = os.path.join(cls.tmp.name, k)
            with open(cls.paths[k], "wb") as fh:
                fh.write(v)
        cls.serial = F.find_serial_descriptor(cls.stock[:F.MCU_LIMIT])[1]

    def setUp(self):
        for p in (mock.patch.object(B.time, "sleep"),
                  mock.patch.object(T.subprocess, "Popen", side_effect=OSError)):
            p.start()
            self.addCleanup(p.stop)

    def run_tool(self, w, cmd, *extra, commit=True):
        argv = [cmd]
        if cmd in ("prepare", "try", "finish"):
            argv += ["--fx3", self.paths["fx3"], "--bit", self.paths["bit"],
                     "--allow-unknown-images"]
        if cmd in ("prepare", "try", "finish", "restore"):
            argv += ["--backup", self.paths["backup"]]
        if commit and cmd not in ("try", "status"):
            argv.append("--commit")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = T.main(argv + list(extra), w)
        self.text = out.getvalue()
        return rc

    def ok(self, w, cmd, **kw):
        self.assertEqual(self.run_tool(w, cmd, **kw), 0, self.text)

    def assertStock(self, w):
        w.power_cycle()
        self.assertEqual(w.state, "stock")
        self.assertEqual(T.differing(w.flash, self.stock), [])

    def installed(self):
        w = World(self.stock)
        self.ok(w, "prepare")
        w.power_cycle()
        self.ok(w, "try")
        self.ok(w, "finish")
        w.power_cycle()
        return w

    def test_install_then_restore(self):
        w = World(self.stock)
        self.ok(w, "prepare")
        w.power_cycle()
        self.assertEqual(w.state, "bootloader")
        ops = w.ops
        self.ok(w, "try")
        self.assertEqual((w.state, w.ops), ("camlink", ops))     # RAM only
        w.power_cycle()
        self.assertEqual(w.state, "bootloader")                  # and gone after a replug
        self.ok(w, "try")
        self.ok(w, "finish")
        w.power_cycle()
        self.assertEqual((w.state, w.serial), ("camlink", self.serial))
        self.assertEqual(w.flash[0x40000:0x100000], self.stock[0x40000:0x100000])
        self.assertEqual(w.flash[0x3F0000:], self.stock[0x3F0000:])
        n, inv, magic = struct.unpack_from("<III", w.flash, 0x100000)
        self.assertEqual((n, n ^ inv, magic), (len(self.bit), 0xFFFFFFFF, T.NEW_BIT_MAGIC))
        self.assertEqual(bytes(w.flash[0x100100:0x100100 + n]), self.bit)
        self.assertNotIn(0x3F, w.wrote)
        self.ok(w, "restore")
        self.assertStock(w)

    def test_dry_runs_write_nothing(self):
        w = World(self.stock)
        for cmd in ("test-write", "prepare", "restore"):
            self.ok(w, cmd, commit=False)
        self.assertEqual((w.ops, bytes(w.flash)), (0, self.stock))
        w = self.installed()
        ops = w.ops
        self.ok(w, "restore", commit=False)
        self.assertEqual(w.ops, ops)

    def test_firmware_that_never_enumerates_is_recoverable(self):
        w = World(self.stock, new_works=False)
        self.ok(w, "prepare")
        w.power_cycle()
        self.assertEqual(self.run_tool(w, "try"), 1)
        self.assertNotEqual(self.run_tool(w, "finish"), 0)       # cannot be made permanent
        w.power_cycle()
        self.assertEqual(w.state, "bootloader")
        self.ok(w, "restore")
        self.assertStock(w)

    def cut_points(self, total):
        # First and last operations one by one, the middle sampled.
        return sorted(set(range(1, 6)) | set(range(max(1, total - 8), total + 1))
                      | set(range(1, total + 1, max(1, total // 25))))

    def check_cuts(self, make, cmd):
        ref = make()
        start = ref.ops
        self.ok(ref, cmd)
        for n in self.cut_points(ref.ops - start):
            with self.subTest(cmd=cmd, cut=n):
                w = make()
                w.cut_at = w.ops + n
                self.run_tool(w, cmd)
                self.assertFalse(w.alive)
                w.power_cycle()
                self.assertIn(w.state, ("stock", "bootloader", "camlink"))
                self.ok(w, "restore")
                self.assertStock(w)

    def test_power_cut_during_prepare(self):
        self.check_cuts(lambda: World(self.stock), "prepare")

    def test_power_cut_during_finish(self):
        def make():
            w = World(self.stock)
            self.ok(w, "prepare")
            w.power_cycle()
            self.ok(w, "try")
            return w
        self.check_cuts(make, "finish")

    def test_power_cut_during_restore(self):
        done = self.installed().flash
        self.check_cuts(lambda: World(done), "restore")

    def test_lost_write_is_retried(self):
        w = World(self.stock)
        w.drop = lambda op, addr: op == 50
        self.ok(w, "prepare")
        self.assertIn("trying again", self.text)

    def test_bitstream_failure_leaves_card_stock(self):
        w = World(self.stock)
        w.drop = lambda op, addr: addr == 0x100500
        self.assertEqual(self.run_tool(w, "prepare"), 1)
        self.assertIn("still stock", self.text)
        self.assertNotIn(0, w.wrote)
        w.power_cycle()
        self.assertEqual(w.state, "stock")

    def test_test_write(self):
        w = World(self.stock)
        self.ok(w, "test-write")
        self.assertEqual((w.wrote, bytes(w.flash)), ({T.SCRATCH_BLOCK}, self.stock))

    def test_test_write_through_the_new_firmware(self):
        w = World(self.stock)
        self.ok(w, "prepare")
        w.power_cycle()
        self.ok(w, "try")
        before, w.wrote = bytes(w.flash), set()
        self.ok(w, "test-write", commit=False)
        self.assertEqual(w.wrote, set())
        self.ok(w, "test-write")
        self.assertEqual((w.wrote, bytes(w.flash)), ({T.SCRATCH_BLOCK}, before))
        w.drop = lambda op, addr: addr == 0x3E1000              # a write that never lands
        self.assertEqual(self.run_tool(w, "test-write"), 1)
        w.drop = None
        self.assertEqual(bytes(w.flash), before)
        w.flash[0x3E0000] = 0
        self.assertEqual(self.run_tool(w, "test-write"), 1)     # the boot guard's log: left alone

    def one_start_path(self):
        img = self.fx3.replace(b"NEWFW" + GUARD, b"NEWFW" + GUARD)
        body = bytearray(img[12:-12])
        i = body.index(GUARD) + len(GUARD) + 64
        body[i:i + 20] = b"CAMLINK-ONE-START-1\0"
        img = img[:12] + bytes(body) + struct.pack("<III", 0, 0x40003000,
            sum(struct.unpack(f"<{len(body) // 4}I", body)) & 0xFFFFFFFF)
        path = os.path.join(self.tmp.name, "one")
        with open(path, "wb") as fh:
            fh.write(img)
        return path

    def test_whole_plan(self):
        """Way back, one start from the flash, then the permanent install, then the way back again."""
        w = World(self.stock)
        self.ok(w, "prepare")
        w.power_cycle()
        self.ok(w, "try")
        self.ok(w, "test-write")
        self.ok(w, "restore")
        self.assertStock(w)
        self.ok(w, "prepare")
        w.power_cycle()
        self.assertEqual(w.state, "bootloader")
        self.ok(w, "try")
        with mock.patch.dict(self.paths, fx3=self.one_start_path()):
            self.ok(w, "finish")
        self.assertIn("one-start", self.text)
        w.power_cycle()
        self.assertEqual(w.state, "camlink")
        w.power_cycle()
        self.assertEqual(w.state, "bootloader")
        self.ok(w, "try")
        self.ok(w, "finish")
        self.assertNotIn("one-start", self.text)
        for _ in range(3):
            w.power_cycle()
            self.assertEqual(w.state, "camlink")
        self.ok(w, "restore")
        self.assertStock(w)

    def test_power_cut_during_the_one_start_install(self):
        def make():
            w = World(self.stock)
            self.ok(w, "prepare")
            w.power_cycle()
            self.ok(w, "try")
            return w
        with mock.patch.dict(self.paths, fx3=self.one_start_path()):
            self.check_cuts(make, "finish")

    def test_refusals(self):
        other = stock_flash("B00OTHER12345")
        w = World(other)
        self.assertEqual(self.run_tool(w, "prepare"), 1)
        self.assertEqual(self.run_tool(w, "restore"), 1)
        self.assertEqual(w.ops, 0)
        changed = bytearray(self.stock)
        changed[0x50000] ^= 1
        w = World(changed)
        self.assertEqual(self.run_tool(w, "prepare"), 1)
        self.assertEqual(w.ops, 0)
        w = World(self.stock)
        self.assertEqual(self.run_tool(w, "try"), 1)
        self.assertEqual(self.run_tool(w, "finish"), 1)
        self.assertEqual(w.ops, 0)
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(B.CardError):
            T.load_release(self.paths["fx3"], "fx3", False)
        for bad in (self.fx3[:-1] + bytes([self.fx3[-1] ^ 1]), self.fx3[:1000], b"", self.bit):
            with self.assertRaises(B.CardError):
                T.check_fx3(bad)
        with self.assertRaises(B.CardError):
            T.check_bitstream(self.bit.replace(bytes.fromhex("41111043"), bytes.fromhex("41113043")))

    def test_no_permanent_install_without_boot_guard(self):
        w = World(self.stock)
        self.ok(w, "prepare")
        w.power_cycle()
        plain = bytearray(self.fx3)
        i = plain.index(GUARD)
        plain[i] ^= 4                       # "GAMLINK..."
        n = struct.unpack_from("<I", plain, 4)[0]
        struct.pack_into("<I", plain, len(plain) - 4,
                         sum(struct.unpack_from(f"<{n}I", plain, 12)) & 0xFFFFFFFF)
        path = os.path.join(self.tmp.name, "plain")
        with open(path, "wb") as fh:
            fh.write(plain)
        with mock.patch.dict(self.paths, fx3=path):
            self.ok(w, "try")
            ops = w.ops
            self.assertEqual(self.run_tool(w, "finish"), 1)
            self.assertIn("no boot guard", self.text)
            self.assertEqual(w.ops, ops)

    def test_restore_after_the_firmware_removed_itself(self):
        w = self.installed()
        w.flash[:2] = bytes(2)              # bootguard.c: signature, then the block, then its log
        w.flash[0x3E0000:0x3E0009] = b"\0" + b"\x0f" * 7 + b"\0"
        w.power_cycle()
        self.assertEqual(w.state, "bootloader")
        self.ok(w, "restore")
        self.assertStock(w)

    def test_blocks_outside_the_plan_are_refused(self):
        w = World(self.stock)
        card = T.WritableCard(StockHid(w), [5], w)
        for f in (lambda: card.erase(0), lambda: card.program(0, bytes(256))):
            with self.assertRaises(B.CardError):
                f()
        self.assertEqual(w.ops, 0)


if __name__ == "__main__":
    unittest.main()
