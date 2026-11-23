<!-- SPDX-License-Identifier: Apache-2.0 OR MIT -->

# amlboot: a host tool for the Amlogic USB boot protocol

Boots Amlogic SoCs over the BootROM USB protocol, and gives raw access to that protocol's
primitives. Host side only; ships no vendor blobs.

Packaging: hatchling, `src/` layout, one `amlboot` console script. CLI: click. USB: pyusb.

Each protocol fact carries its provenance:
- **[hw]** measured on an S905X "Le Potato" (GXL) in the lab;
- **[rom]** read from the GXL BootROM dump (`gxl-s905x-bootrom.bin`);
- **[bl2]** read from the GXL BL2 disassembly (Thumb-2 behind an AArch64 entry stub);
- **[src]** taken from vendor or community sources, not checked here.

Untagged statements are design choices.

## 1. Stages

One USB link (`1b8e:c003`). The command set the device answers depends on the boot stage.
`IDENTIFY` (request `0x20`) returns 8 bytes. Bytes [0..1] are the ROM version, [2..3] the stage
major.minor, [4] "needs password" and [5] "password ok" **[src]**.

| Stage   | major.minor | Potato                                                   |
|---------|-------------|----------------------------------------------------------|
| BootROM | 0.0         | `02 02 00 00 00 01 00 00` **[hw]**                       |
| GX BL2  | 0.8         | `02 02 00 08 00 01 00 00` **[hw]**                       |
| G12 BL2 | 1.8         | **[bl2]**                                                |
| U-Boot  | —           | the device leaves the bus once U-Boot starts **[hw]**    |

## 2. ROM command set (GXL)

The ROM decodes these requests in two handlers, `0xd90441a0` (setup) and `0xd9044330` (data)
**[rom]**. GX BL2 answers the same requests in its USB loop: `IDENTIFY`, `READ_MEM`,
`WR_LARGE_MEM` and `RUN_IN_ADDR` are used at stage 0.8 **[hw]**.

| Req  | Name         | Notes |
|------|--------------|-------|
| 0x01 | WRITE_MEM    | control OUT, ≤64 B, address in `wValue:wIndex` |
| 0x02 | READ_MEM     | control IN, ≤64 B |
| 0x03 | FILL_MEM     | list of (addr, value) pairs |
| 0x04 | MODIFY_MEM   | opcode in `wValue`, see below; faults the GXL ROM |
| 0x05 | RUN_IN_ADDR  | jump; bit `0x10` of the address keeps USB powered |
| 0x06 | WRITE_AUX    | accepted **[hw]** |
| 0x07 | READ_AUX     | accepted, returns 0 on GXL **[hw]** |
| 0x11 | WR_LARGE_MEM | control OUT `(addr, size, 0, 0)`, then bulk OUT blocks |
| 0x12 | RD_LARGE_MEM | control OUT `(addr, size, 0, 0)`, then bulk IN blocks **[hw]** |
| 0x20 | IDENTIFY     | 8 bytes, see §1 |
| 0x35 | PASSWORD     | unlock a secured device |

MODIFY_MEM payload is `mem, data, mask, mem2`. Opcodes from the ROM jump table `0xd9046148`
**[rom]**:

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

On GXL, MODIFY_MEM is unusable. The ROM runs with the MMU off (SCTLR_EL3.M cleared at
`0xd904046c`), so every access is to Device memory and a misaligned one faults. The handler
loads `mem` and `mem2` as 64-bit values from payload offsets 0 and 12, so one of the two loads
is always misaligned **[rom]**. Any MODIFY_MEM resets the device **[hw]**.

READ_MEM of the ROM's own work area (`0xd900f820`) also resets it **[hw]**.

**WR_LARGE priming [hw]:** at the ROM stage, a WR_LARGE sent as the first transaction after
enumeration hangs the device. Any earlier control transaction except READ_MEM prevents it. The
tool sends `IDENTIFY` first.

## 3. Later-stage command set (future scope, not implemented)

U-Boot's USB gadget and G12 BL2 answer requests the ROM does not **[src]**:

| Req       | Name             | Stage   | Purpose |
|-----------|------------------|---------|---------|
| 0x30/0x31 | TPL_CMD/STAT     | U-Boot  | run a command string, read its status |
| 0x32/0x33 | WRITE/READ_MEDIA | U-Boot  | bulk partition data, armed by a command |
| 0x34      | BULKCMD          | U-Boot  | run a command, 512 B reply on bulk IN |
| 0x36      | NOP              | later   | liveness ping |
| 0x50/0x60 | GET/WRITE_AMLC   | G12 BL2 | chunked image download |

Only `0x50`/`0x60` is implemented, for the G12 flow.

## 4. Transport and primitives

- **Device selection:** by bus-port path. With several `1b8e` devices and no path, fail rather
  than pick one.
- **Endpoints:** bulk EP1 IN / EP2 OUT, 512 B **[src]**.
- **Errors:** `NotFound`, `PermissionDenied` (device node not accessible, reported as such, not as
  a timeout), `Timeout`, `ProtocolError`. Every transfer has an explicit timeout.
- **Code returning to the ROM** (e.g. a U-Boot SPL that initialises DRAM, then returns to the
  ROM's USB loop): while it runs, nothing services the USB controller. The G12 ROM (3.2) answers a
  request that waited for it, but after two or more requests abandoned on timeout and sent again it
  never answers again (measured on an AML-A311D-CC, G12B, ROM 3.2). `run(wait=True)` therefore waits with a single IDENTIFY, bounded by
  the transfer timeout (10 s by default), and never retries it.
- **READ_MEM / WRITE_MEM:** split into 64 B transfers.
- **WR_LARGE_MEM / RD_LARGE_MEM:** blocks of 4 KiB by default (see the G12 points below); split
  transfers over 65535 blocks. A write ends with one smaller block for what does not fill a whole one. The G12 ROM
  stores whole 32-bit words, for WR_LARGE_MEM and for WRITE_MEM to an aligned address (a 70-byte
  block writes 72 bytes, the last two garbage); a write ending inside a word is completed with the
  bytes READ_MEM returns there, so nothing past the data changes. `write_mem` does the same (measured on an AML-A311D-CC,
  ROM 3.2; not checked on GX).
- **G12 WR_LARGE_MEM with large blocks:** until the ROM has received a WR_LARGE_MEM with 4 KiB
  blocks, it drops WR_LARGE_MEM with larger blocks without an error: none of their data lands, write
  after write. One 4 KiB-block write, at any address, is enough; larger blocks then land everywhere
  (measured on an AML-A311D-CC, ROM 3.2, after power-on and after a return from the SPL). A BL2 image
  written that way fails the ROM's check on RUN (`CHK:1F` on its console). Hence 4 KiB blocks by
  default. `write` uses WRITE_MEM unless asked for WR_LARGE_MEM (`--large`); GX requires WRITE_MEM
  for its SPL.
- **G12 RD_LARGE_MEM:** with 32 KiB blocks, the ROM returns the data intact, then times out on
  every further request until power-off; 4 KiB blocks work read after read (measured on an
  AML-A311D-CC, ROM 3.2; 8 and 16 KiB not tried).
- **RUN_IN_ADDR:** keep-power by default; the next stage reuses the enumerated controller.
- **Checksum:** little-endian 32-bit word add-sum; a 1–3 byte tail is zero-extended. It is used
  by AMLS and by the BL2 `0xc0e0` check.

## 5. SoC profiles

One profile per family: `gx`, `axg`, `g12`, each holding the BL2 load address, parameter-block
address, U-Boot address and flow. `--soc` selects one.

Without `--soc`, the tool reads GX's GP_CFG0 at `0xc8100240`. `0x5` means GX in USB boot mode
(also readable at `0xda100240`) **[hw]**. Neither `0xc8100220` (`0x2` at the ROM stage) nor
`0xc8013c24` (`0x53488eba`) identifies the family **[hw]**. Boards never appear in the tool.

## 6. Images

Input is the plain `u-boot.bin` from the FIP build. On GX it is split at `0xC000`: BL2, then the
FIP **[src]** **[hw]**. Before sending, the tool checks the `@AML` magic (`0x4c4d4140` at `+0x10`)
and that the file is larger than the BL2 part.

## 7. CLI

```
amlboot identify
amlboot read  ADDR LEN [-o FILE] [--large [--block N]]   # hexdump, or raw bytes to FILE
amlboot write ADDR FILE [--large [--block N]]   # WRITE_MEM, or WR_LARGE_MEM with --large
amlboot run   ADDR [--no-keep-power] [--wait]   # --wait: until the code returns to the ROM
amlboot boot  u-boot.bin [--soc gx|axg|g12] [--load ADDR:FILE ...]
```

Global options: `--device BUS-PORT`, `--timeout`, `-v` (python `logging`). FILL, MODIFY, AUX and
PASSWORD are library calls only.

## 8. Testing

- **Unit tests**, against a fake device that records control and bulk transfers:
  - checksum with 1/2/3-byte tails;
  - WR_LARGE last block and splitting;
  - 64 B READ_MEM splitting;
  - MODIFY encoding;
  - AMLC parsing and AMLS replies;
  - parameter blocks, byte for byte;
  - the GX transfer sequence;
  - the CLI.
- **Hardware tests** (pytest marker `hw`), on the potato:
  - every ROM primitive;
  - `boot`, also with a `--load` boot script that U-Boot runs.
- **Not hardware-tested:**
  - G12 and AXG (no board in USB mode);
  - PASSWORD (the potato is not locked);
  - MODIFY_MEM (faults the GXL ROM).
