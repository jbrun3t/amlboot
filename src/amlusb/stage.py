# SPDX-License-Identifier: Apache-2.0 OR MIT
"""G12 staged writes: memory outside the BootROM image window, written by code the ROM runs.

The SM1 ROM (S905D3, ROM 3.2) refuses WRITE_MEM and WR_LARGE_MEM outside its image window
0xfffa0000-0xfffaffff, SRAM and DRAM alike, and drops off the bus when it does. The G12B ROM accepts
them. Only SM1 needs staging, but its ROM version is G12B's, so every G12 write outside the window
is staged.

Each chunk goes in a signed image with a copier (copier/g12_stage.c): the ROM runs it from the
window, it copies the chunk to its destination, compares, reports in the image and returns to the
ROM. About 45 ms per chunk (measured on an AML-S905D3-CC).
"""

import struct
from pathlib import Path

from amlusb.image import G12_PAYLOAD_OFFSET, G12_PAYLOAD_SIZE, g12_image
from amlusb.rom import BLOCK, Device
from amlusb.soc import PROFILES, Profile, detect
from amlusb.transport import ProtocolError

# built from copier/g12_stage.c
COPIER	= (Path(__file__).with_name("copier") / "g12_stage.bin").read_bytes()
PARAMS	= 0xC0				# copier parameters: offset in the payload (g12_stage.c)
DATA	= 0x100				# the data to copy: offset in the payload
CHUNK	= G12_PAYLOAD_SIZE - DATA	# data per copier run
DONE	= 0x454E4F44			# "DONE", the copier's last write
assert len(COPIER) <= PARAMS


def _outside(profile: Profile, addr: int, length: int) -> bool:
    if profile.window is None:
        return False
    start, end = profile.window
    return not (start <= addr and addr + length <= end)


def write(dev: Device, addr: int, data: bytes, profile: Profile | None = None, block: int | None = None) -> None:
    """Write `data` at `addr` the way the ROM of `profile`'s family takes it.

    Outside the family's image window the write is staged, in the copier's own transfers whatever
    `block`. Otherwise it is WR_LARGE_MEM in `block`-byte blocks, or WRITE_MEM without `block`.
    Without `profile`, the family is detected only when some family would stage this write: a write
    inside every window works on a ROM whose version `detect` does not know.
    """
    if profile is None and any(_outside(p, addr, len(data)) for p in PROFILES.values()):
        profile = detect(dev)
    if profile is not None and _outside(profile, addr, len(data)):
        write_staged(dev, profile, addr, data)
    elif block:
        dev.write_large(addr, data, block)
    else:
        dev.write_mem(addr, data)


def write_staged(dev: Device, profile: Profile, addr: int, data: bytes) -> None:
    """Write `data` at `addr`, a chunk per ROM run of the copier from `profile`'s image window.

    The window holds the copier image while it runs, so `addr` must lie outside it.
    """
    data = bytes(data)
    start, end = profile.window
    if addr < end and addr + len(data) > start:
        raise ProtocolError(f"staged write {addr:#x}+{len(data):#x} overlaps the image window")
    params = start + G12_PAYLOAD_OFFSET + PARAMS
    for off in range(0, len(data), CHUNK):
        chunk = data[off : off + CHUNK]
        payload = bytearray(COPIER.ljust(DATA, b"\0"))
        # done starts as a value the copier never reports
        struct.pack_into("<IIII", payload, PARAMS, addr + off, len(chunk), 0, 0)
        dev.write_large(start, g12_image(bytes(payload) + chunk), block=BLOCK)
        dev.run(start, wait=True)
        _, _, differ, done = struct.unpack("<IIII", dev.read_mem(params, 16))
        where = f"staged write at {addr + off:#x}"
        if done != DONE:
            raise ProtocolError(f"{where}: copier did not finish")
        if differ:
            raise ProtocolError(f"{where}: {differ} bytes differ")
