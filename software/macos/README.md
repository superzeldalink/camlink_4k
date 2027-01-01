# macOS backup and flash tools

For the 1st gen Elgato Cam Link 4K (USB `0fd9:0066`/`0fd9:0067`), when no Linux PC is at hand. Python 3
only for the backup; the flash tool also needs libusb (`brew install libusb`).

`camlink_backup.py` is a macOS port of the `info` and `dump` commands of
[cl4k-fwtool](https://github.com/schlarpc/elgato-cam-link-4k-firmware-re) (MIT, see
`LICENSES/MIT-cl4k-fwtool.txt`). `fwimage.py` and the stock flash protocol come from the same project.

## Backup (read-only)

```bash
python3 camlink_backup.py info
python3 camlink_backup.py dump stock.bin   # Reads the flash twice, compares, checks, saves.
python3 camlink_backup.py check stock.bin
```

Keep a second copy elsewhere. **Never publish a backup**: it holds the card's serial number and
copyrighted firmware.

## Flash

Nothing is written without `--commit`.

| Command      | What it does                                                            | Used on a real card |
|--------------|-------------------------------------------------------------------------|---------------------|
| `status`     | Shows the firmware the card is running                                  | Yes                 |
| `test-write` | Writes one unused block, then blanks it                                 | Yes, one card       |
| `prepare`    | Writes the FPGA bitstream, then blanks the boot block                   | Yes, one card       |
| `try`        | Runs the new firmware from RAM, no flash write                          | Yes, one card       |
| `finish`     | Writes the new firmware to the boot block                               | **No, simulated only** |
| `restore`    | Back to the stock backup                                                | **No, simulated only** |

After `prepare`, the card starts in the FX3 USB bootloader and the stock firmware no longer runs: each
power up needs a `try`, until `finish` or `restore`.

```bash
python3 camlink_flash.py prepare --backup stock.bin --fx3 fx3.img --bit camlink_4k.bit
python3 camlink_flash.py try     --backup stock.bin --fx3 fx3.img --bit camlink_4k.bit
```

- The files are those of release `2026_10_12`; anything else needs `--allow-unknown-images` (e.g. an
  `fx3.img` built from this branch).
- On the tested card, the DRAM leveling of that release's `fx3.img` failed (no NV12 video). The firmware of
  this branch works there. **Do not `finish` with a firmware that has not been tested with `try`.**
- After a power up, the first `try` often does not come back: run it again (not understood).

Use at your own risk: a mistake here can leave the card unusable.

## Tests

Against a simulated card, no hardware needed:

```bash
python3 -m unittest
```
