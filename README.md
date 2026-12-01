<!-- SPDX-License-Identifier: Apache-2.0 OR MIT -->

# amlusb

A host tool for Amlogic SoCs in USB boot mode. It talks to the BootROM over USB to:

- read and write memory and run code, one request at a time;
- boot a board with a U-Boot SPL and its FIT image;
- boot a board with Amlogic's BL2 and a `u-boot.bin`;
- turn a G12 board's Amlogic board configuration (`acs.bin`) into U-Boot SPL board data, offline.

It runs on the host only and ships no Amlogic binary. The second half of this document records
what is known of the USB protocol.

- [Installation](#installation)
- [Usage](#usage)
- [The USB boot protocol](#the-usb-boot-protocol)
- [BootROM behaviour per family](#bootrom-behaviour-per-family)
- [Boot flows](#boot-flows)

## Installation

Python 3.11 or later, with `click` and `pyusb` (libusb):

```
pip install .
```

The device enumerates as USB vendor `1b8e` (product `c003`). The user needs write access to its
device node; without it the tool reports a permission error and names the vendor ID for the udev
rule.

The tests are a separate project, `amlusb-tests`.

## Usage

```
amlusb [--device BUS-PORT] [--timeout SECONDS] [-v | -vv] COMMAND ...
```

- `--device`: USB path of the board, such as `1-3`. Required when several boards are attached;
  the tool never picks one.
- `--timeout`: seconds allowed for each transfer and for the device to appear (10 by default).
- `-v` logs each step of a boot flow with its time, `-vv` every transfer.

Numbers are decimal or `0x` hexadecimal.

### SoC family

The commands that depend on the SoC take `--soc gx|axg|g12`:

| Family | SoCs | Detected |
|--------|------|----------|
| `gx`   | GXBB (S905), GXL (S905X, S805X), GXM | BootROM 2.x |
| `g12`  | G12A (S905X2, S905Y2), G12B (A311D, S922X), SM1 (S905X3, S905D3) | BootROM 3.2 |
| `axg`  | AXG (A113) | never: always give `--soc axg` |

Without `--soc`, the family comes from the BootROM version that `identify` reports. Versions seen:
2.0 on GXBB, 2.2 and 2.4 on GXL, 3.2 on G12B and SM1. The G12A and AXG versions are not known. A
version outside the table is refused and needs `--soc`.

### identify

```
$ amlusb identify
ROM 3.2, stage 0.0
password: not required, ok
```

### read, write, run

```
amlusb read ADDR LENGTH [-o FILE] [--large [--block N]]
amlusb write ADDR FILE [--large [--block N]] [--soc FAMILY]
amlusb run ADDR [--wait] [--no-keep-power]
```

- `read` prints a hexdump, or writes the raw bytes to `-o FILE`.
- Both use 64-byte control transfers by default (`READ_MEM`, `WRITE_MEM`). `--large` uses bulk
  blocks instead (`RD_LARGE_MEM`, `WR_LARGE_MEM`), 4 KiB each unless `--block` says otherwise.
- On a G12 BootROM, a `write` outside the image window `0xfffa0000-0xfffaffff` is
  [staged](#staged-writes-g12); `--large` and `--block` then have no effect.
- The block sizes each BootROM accepts are in
  [BootROM behaviour per family](#bootrom-behaviour-per-family).
- `run --wait` returns once the code has given control back to the BootROM, or fails after
  `--timeout`.
- `run` keeps the USB controller powered for the code it starts; `--no-keep-power` does not.

Never read or write outside the image window of an SM1 board with `read` or with a `write` forced
to another family: the BootROM [drops the session](#sm1-s905x3-s905d3).

### spl: boot a U-Boot SPL and its FIT

```
amlusb spl SPL FIT [--fit-addr ADDR] [--fw-dir DIR] [--load ADDR:FILE ...] [--soc FAMILY]
```

`SPL` is the signed SPL (`spl/u-boot-spl-signed.bin`), `FIT` the image it boots
(`u-boot-amlogic.fit.itb` on GXL, `u-boot-amlogic.fit.fit` on GXBB and G12).

```
# GXL, FIT address of a 512 MiB board
amlusb spl u-boot-spl-signed.bin u-boot-amlogic.fit.itb --fit-addr 0x08000000

# G12, with a kernel and its devicetree for U-Boot to boot
amlusb spl u-boot-spl-signed.bin u-boot-amlogic.fit.fit --fw-dir fw \
       --load 0x08080000:Image --load 0x08008000:board.dtb
```

- `--fit-addr`: where the SPL expects the FIT in DRAM, `0x20000000` by default. It is a property
  of the SPL build.
- `--fw-dir`: G12 only, required. The directory holding the DRAM training firmware
  `lpddr4_1d.fw`, `lpddr4_2d.fw` and `piei.fw`.
- `--load`: more files written to DRAM after the FIT.

The sequence is in [U-Boot SPL flow](#u-boot-spl-flow).

### boot: boot through Amlogic's BL2

```
amlusb boot u-boot.bin [--soc FAMILY] [--load ADDR:FILE ...]
```

`u-boot.bin` is the plain image of Amlogic's FIP build. `--load` is for GX and AXG only.

### acs dump

```
amlusb acs dump acs.bin [--hw-id N] [--entry N]
```

Prints, as a devicetree fragment, the board data the U-Boot SPL takes on G12: the board's register
writes and its LPDDR4 settings.

- `--entry N`: use the DRAM entry Amlogic's BL2 reports as `Cfg ... cur: N`. Default: the first
  LPDDR4 entry.
- `--hw-id N`: what the board's hardware ID reads, for an ACS that serves several board variants.
- An ACS that sets the DDR PLL itself is refused: the SPL does not take that.

### As a library

```python
from amlusb.usb import Device
from amlusb import stage

dev = Device.open()                    # sends IDENTIFY first
print(dev.identify())
stage.write(dev, 0x01000000, data)     # staged when the BootROM requires it
dev.run(0xfffa0000, wait=True)
```

`Device` also has the requests the command line does not expose: `fill_mem`, `modify_mem`,
`write_aux`, `read_aux` and `password`. Errors derive from `amlusb.usb.Error`: `NotFound`,
`PermissionDenied`, `Timeout`, `ProtocolError`.

## The USB boot protocol

Each fact carries its source:

- **[hw]** measured on a board; "Le Potato" (S905X, GXL, BootROM 2.2) unless another is named;
- **[rom]** read from a BootROM;
- **[bl2]** read from Amlogic's GXL BL2;
- **[src]** taken from Amlogic or community sources, not checked.

### Stages and IDENTIFY

The device keeps one USB identity (`1b8e:c003`) from the BootROM to Amlogic's BL2. Bulk endpoints
are EP1 IN and EP2 OUT, 512 bytes **[src]**. Which requests it answers depends on the stage.

`IDENTIFY` (`0x20`) returns 8 bytes: BootROM version major and minor, stage major and minor,
"password required", "password accepted" **[src]**. The last two bytes are not understood.

| Stage | major.minor | Reply on Le Potato |
|-------|-------------|--------------------|
| BootROM | 0.0 | `02 02 00 00 00 01 00 00` **[hw]** |
| Amlogic's GX BL2 | 0.8 | `02 02 00 08 00 01 00 00` **[hw]** |
| Amlogic's G12 BL2 | 1.8 | **[bl2]** |
| U-Boot | | the device leaves the bus when U-Boot starts **[hw]** |

### BootROM requests

All are vendor control requests. The address travels in `wValue` (high half) and `wIndex` (low
half) unless noted.

| Request | Name | Transfer |
|---------|------|----------|
| `0x01` | WRITE_MEM | control OUT, up to 64 bytes |
| `0x02` | READ_MEM | control IN, up to 64 bytes |
| `0x03` | FILL_MEM | control OUT: (address, value) pairs of 32-bit words |
| `0x04` | MODIFY_MEM | control OUT: opcode in `wValue`, payload `mem, data, mask, mem2` |
| `0x05` | RUN_IN_ADDR | control OUT: the address again as data, bit 4 set to keep USB powered |
| `0x06` | WRITE_AUX | accepted **[hw]** |
| `0x07` | READ_AUX | accepted, reads 0 on GXL **[hw]** |
| `0x11` | WR_LARGE_MEM | control OUT `(address, size, 0, 0)`, block size in `wValue`, block count in `wIndex`, then the blocks on bulk OUT |
| `0x12` | RD_LARGE_MEM | the same, the blocks on bulk IN **[hw]** |
| `0x20` | IDENTIFY | control IN, 8 bytes |
| `0x35` | PASSWORD | control OUT: unlocks a secured device |

The block count is 16 bits: the tool splits a transfer above 65535 blocks. The two zero words of
the WR_LARGE_MEM and RD_LARGE_MEM header are not understood.

MODIFY_MEM opcodes **[rom]**, GXL:

| op | operation |
|----|-----------|
| 0 | `*mem = data` |
| 1 | `*mem = data & mask` |
| 2 | `*mem = *mem \| mask` |
| 3 | `*mem = data & ~mask` |
| 4 | `*mem = (*mem & ~mask) \| (data & mask)` |
| 5 | `*mem = *mem2` |
| 6 | `*mem = *mem2 & mask` |
| 7 | copy `data` words from `mem2` to `mem` |

### Requests of later stages

U-Boot's Amlogic USB gadget and Amlogic's G12 BL2 answer requests the BootROM does not **[src]**:

| Request | Name | Stage | Purpose |
|---------|------|-------|---------|
| `0x30`, `0x31` | TPL_CMD, TPL_STAT | U-Boot | run a command string, read its status |
| `0x32`, `0x33` | WRITE_MEDIA, READ_MEDIA | U-Boot | partition data on bulk, armed by a command |
| `0x34` | BULKCMD | U-Boot | run a command, 512-byte reply on bulk IN |
| `0x36` | NOP | later stages | liveness check |
| `0x50`, `0x60` | GET_AMLC, WRITE_AMLC | G12 BL2 | image download |

The tool implements `0x50` and `0x60` only.

### BootROM image (G12)

The G12 BootROM only runs an image it can check. The tool builds one, laid out as U-Boot's
`mkimage -T amlimage` does: 64 KiB, a header at `0x10` starting with `@AML`, the SHA-256 of the
header and of everything after the digest, and the payload at `0x1000`, which the BootROM runs at
`0xfffa1000`. The BootROM checks the image on every RUN_IN_ADDR.

## BootROM behaviour per family

### All families

- **First transfer [hw]:** at the BootROM stage, a WR_LARGE_MEM sent as the first request after
  enumeration hangs the device. Any earlier control request other than READ_MEM prevents it. The
  tool sends IDENTIFY when it opens the device.
- **Code that returns to the BootROM:** code started by RUN_IN_ADDR may return, and the BootROM
  then serves USB again. The [U-Boot SPL flow](#u-boot-spl-flow) and
  [staged writes](#staged-writes-g12) rely on this. While that code runs, nothing serves the
  USB controller.

### GX

- **MODIFY_MEM resets the device [hw].** The BootROM runs with the MMU off, so every access is to
  device memory and must be aligned. The handler loads `mem` and `mem2` as 64-bit values from
  payload offsets 0 and 12: one of the two is always misaligned **[rom]**.
- **READ_MEM of the BootROM's work area** (`0xd900f820`) resets the device **[hw]**.
- **WR_LARGE_MEM does not reach the BootROM's SRAM [hw]:** 48 KiB written to `0xd9000000` read
  back different from the first byte. The image the BootROM runs must be written with WRITE_MEM.
- **WR_LARGE_MEM and RD_LARGE_MEM to DRAM**, once the DRAM is set up, with 1 MiB of random data
  **[hw]**:

  | Block | Write | Read 1 MiB | Data |
  |-------|-------|------------|------|
  | 64 B | 80 KB/s | | boots |
  | 512 B | 1.2 MB/s | | boots |
  | 4 KiB | 3.2 MB/s | 0.77 s | intact |
  | 8 KiB | 4.3 MB/s | 0.66 s | intact |
  | 16 KiB | 5.5 MB/s | 0.59 s | intact |
  | 32 KiB | 7.6 MB/s | 0.54 s | intact |
  | 64 KiB | times out | | |

  64 KiB does not fit the 16-bit block size. The BootROM still answers after that failure.
- GP_CFG0 (`0xc8100240`, also `0xda100240`) reads `0x5` in USB boot mode **[hw]**.

### G12

Measured on an AML-A311D-CC (G12B, BootROM 3.2) unless noted.

- **Whole words:** WR_LARGE_MEM, and WRITE_MEM to an aligned address, store whole 32-bit words. A
  70-byte block writes 72 bytes, the last two garbage. The tool completes a write that ends inside
  a word with the bytes already in memory, so nothing past the data changes.
- **WR_LARGE_MEM block size:** until the BootROM has received a WR_LARGE_MEM with 4 KiB blocks, it
  drops every WR_LARGE_MEM with larger blocks, without an error: no data lands. One write with
  4 KiB blocks, at any address, is enough; larger blocks work afterwards. An image written with the
  dropped blocks fails the BootROM's check on RUN_IN_ADDR (`CHK:1F` on its console). This holds
  after power-on and after code returned to the BootROM. Hence the 4 KiB default.
- **RD_LARGE_MEM block size:** with 32 KiB blocks the data comes back intact, then every further
  request times out until power-off. 4 KiB blocks work read after read. 8 and 16 KiB were not
  tried.
- **Requests while code runs:** the BootROM answers a request that was waiting when the code
  returned. After two or more requests abandoned on timeout and sent again, it never answers
  again. `run --wait` therefore waits with one IDENTIFY, bounded by `--timeout`, and never repeats
  it.

### SM1 (S905X3, S905D3)

The SM1 BootROM (3.2, the version G12B reports) checks the address of every USB request against a
list built into the ROM **[rom]**. It accepts:

- the image window, `0xfffa0000-0xfffaffff`;
- three registers: `0xff800228`, `0xff6345c8` and `0xff80000c`.

Everything else is refused, for reads and writes, SRAM and DRAM alike. The check is done in
software by the BootROM's USB handler, not by the hardware, and it is unconditional: it does not
depend on the DRAM being set up **[rom]** **[hw]**.

A refused request does not return an error. The BootROM stops serving USB, the device leaves the
bus, and the SoC comes back as a fresh BootROM **[hw]**: whatever was loaded is lost.

The G12B BootROM has the same check with a list of refused addresses only: everything else is
accepted, which is why G12B takes writes straight to DRAM **[rom]**.

Consequences:

- The host cannot name a destination outside the window. Data for another address must be carried
  by code that the BootROM runs from the window, 64 KiB at a time: see
  [staged writes](#staged-writes-g12).
- Nothing on an SM1 board may be probed by address to identify it. The tool detects the family
  with IDENTIFY, which carries no address.
- The BootROM version does not tell SM1 from G12B, so the tool stages on every G12 SoC.

## Boot flows

### Staged writes (G12)

A write outside the image window goes through the window. For each chunk of up to `0xef00` bytes,
the tool:

1. builds a [BootROM image](#bootrom-image-g12) holding a small copier (`g12_stage.S`), the destination and the chunk;
2. writes it to the window with WR_LARGE_MEM, 4 KiB blocks;
3. runs it: the copier copies the chunk to its destination, compares, records the number of
   differing bytes and a `DONE` mark in the image, and returns to the BootROM;
4. waits with a single IDENTIFY, then reads the result back from the window.

A chunk takes about 45 ms on an AML-S905D3-CC **[hw]**. The copier ships assembled in `stage.py`.

### U-Boot SPL flow

The SPL takes the place of Amlogic's BL2. Its first run sets the DRAM up and returns to the
BootROM; the host then loads the FIT; its second run finds the DRAM ready and boots the FIT from
RAM.

| Step | GX | G12 |
|------|----|-----|
| 1 | | write `lpddr4_1d.fw` to `0xfffc0000`, `lpddr4_2d.fw` to `0xfffcc100`, `piei.fw` to `0xfffd8200` (staged) |
| 2 | WRITE_MEM the SPL to `0xd9000000` | WRITE_MEM the SPL to `0xfffa0000` |
| 3 | RUN it, wait with one IDENTIFY | the same |
| 4 | WR_LARGE_MEM the FIT to DRAM, 4 KiB blocks | write the FIT to DRAM (staged) |
| 5 | each `--load`, as the FIT | the same |
| 6 | WRITE_MEM the SPL again | the same |
| 7 | RUN it | the same |

Step 6 is needed on G12: the BootROM checks the image on each run, and the first run changed the
SPL's data. On GX the SPL is written again for the same reason, its data having changed; whether
the GX BootROM would refuse it otherwise was not tested.
