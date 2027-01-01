# SPDX-License-Identifier: MIT
"""Runs the tool against a simulated card. No hardware needed: python3 -m unittest"""
import contextlib, io, os, struct, tempfile, unittest
from unittest import mock

import camlink_backup as B
import fwimage as F

SERIAL = "A00TEST123456"


def stock_flash(serial=SERIAL):
    body = b"\x1c\x03" + serial.encode("utf-16le") + bytes(range(256)) * 8
    body += bytes(-len(body) % 4)
    img = b"CY\x1c\xb0" + struct.pack("<II", len(body) // 4, 0x40000000) + body
    img += struct.pack("<II", 0, 0x40000000)
    img += struct.pack("<I", sum(struct.unpack(f"<{len(body) // 4}I", body)) & 0xFFFFFFFF)
    bit = b"\xff\x00Lattice" + os.urandom(5000)
    flash = bytearray(b"\xff" * F.FLASH_SIZE)
    for off, blob in F.build_flash_layout(img, bit):
        flash[off:off + len(blob)] = blob
    return bytes(flash)


class FakeCard:
    """Behaves as described in the reverse engineering docs."""
    serial, pid = SERIAL, 0x66

    def __init__(self, flash, fault=None):
        self.flash, self.fault = flash, fault
        self.update, self.closed, self.sent, self.reads = False, False, [], 0

    def set_report(self, kind, rid, data):
        assert data[0] == rid, "report ID must be the first data byte"
        self.sent.append(rid)
        if rid == 0x01:
            self.update = data[1] == 1
        elif rid == 0x02:
            if not self.update:
                raise B.CardError("bus owned by the FPGA")
            self.req = struct.unpack(">HH", data[1:])
        elif rid == 0x09:
            assert data[1:] == b"\x55\x02\x10"
        else:
            raise AssertionError(f"forbidden report 0x{rid:02x}")

    def get_report(self, kind, rid, length):
        if rid == 0x01:
            return bytes([0 if self.update else 1, B.FILL])
        if rid == 0x0A:
            return (b"\x14\x02\x13\x43" + bytes(28)) + b"\x10"
        assert rid == 0x03 and length == 258
        self.reads += 1
        page, n = self.req
        data = bytearray(self.flash[page * 256:page * 256 + n])
        if self.fault and self.reads == 20000:
            if self.fault == "flip":
                data[7] ^= 1
            elif self.fault == "short":
                n = 0
            elif self.fault == "silent":
                return bytes([B.FILL]) * length
            elif self.fault == "unplug":
                raise B.CardError("device gone")
            elif self.fault == "ctrl-c":
                raise KeyboardInterrupt
        return bytes(data) + struct.pack("<H", n)

    def close(self):
        self.closed = True


class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = os.path.join(self.tmp.name, "flash.bin")
        p = mock.patch.object(B.time, "sleep")
        p.start()
        self.addCleanup(p.stop)

    def run_tool(self, card, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = B.main(list(argv), lambda: card)
        return rc, buf.getvalue()

    def test_good_backup(self):
        card = FakeCard(stock_flash())
        rc, text = self.run_tool(card, "dump", self.out)
        self.assertEqual(rc, 0, text)
        with open(self.out, "rb") as fh:
            self.assertEqual(fh.read(), card.flash)
        self.assertFalse(card.update)
        self.assertTrue(card.closed)
        self.assertEqual(set(card.sent), {0x01, 0x02, 0x09})
        self.assertEqual(self.run_tool(None, "check", self.out)[0], 0)

    def test_faults_save_nothing_and_resume_video(self):
        for fault in ("flip", "short", "silent", "unplug", "ctrl-c"):
            with self.subTest(fault):
                card = FakeCard(stock_flash(), fault)
                rc, _ = self.run_tool(card, "dump", self.out)
                self.assertNotEqual(rc, 0)
                self.assertEqual(os.listdir(self.tmp.name), [])
                self.assertFalse(card.update)
                self.assertTrue(card.closed)

    def test_wrong_content_is_marked_unverified(self):
        for flash in (b"\xff" * F.FLASH_SIZE, bytes(F.FLASH_SIZE), stock_flash("B00OTHER12345")):
            rc, _ = self.run_tool(FakeCard(flash), "dump", self.out)
            self.assertEqual(rc, 1)
            self.assertEqual(os.listdir(self.tmp.name), ["flash.bin.unverified"])
            os.remove(self.out + ".unverified")

    def test_never_overwrites(self):
        with open(self.out, "wb") as fh:
            fh.write(b"old")
        card = FakeCard(stock_flash())
        self.assertEqual(self.run_tool(card, "dump", self.out)[0], 1)
        self.assertEqual(card.sent, [])
        with open(self.out, "rb") as fh:
            self.assertEqual(fh.read(), b"old")

    def test_every_other_report_is_blocked(self):
        card = FakeCard(stock_flash())
        for rid in set(range(256)) - {0x01, 0x02, 0x09}:
            for size in (1, 3, 4, 35, 260):
                with self.assertRaises(B.CardError):
                    B.Card(card)._set(rid, bytes(size))
        with self.assertRaises(B.CardError):
            B.Card(card)._set(0x09, [0x10, 0, 1])
        self.assertEqual(card.sent, [])

    def test_info(self):
        rc, text = self.run_tool(FakeCard(stock_flash()), "info")
        self.assertEqual(rc, 0)
        self.assertIn("20.02.19", text)
        self.assertIn("67", text)


if __name__ == "__main__":
    unittest.main()
