# SPDX-License-Identifier: Apache-2.0 OR MIT
"""G12 staged writes: memory outside the BootROM image window, written by code the ROM runs.

The SM1 ROM (S905D3, ROM 3.2) refuses WRITE_MEM and WR_LARGE_MEM outside its image window
0xfffa0000-0xfffaffff, SRAM and DRAM alike, and drops off the bus when it does. The G12B ROM accepts
them. Only SM1 needs staging; G12 writes outside the window are staged on every G12 for
consistency, so that one flow serves the whole family.

Each chunk goes in a signed image with a copier (g12_stage.S): the ROM runs it from the window, it
copies the chunk to its destination, compares, reports in the image and returns to the ROM.
About 45 ms per chunk (measured on an AML-S905D3-CC).
"""

import struct

from amlboot.image import G12_PAYLOAD_OFFSET, G12_PAYLOAD_SIZE, g12_image
from amlboot.rom import BLOCK, Device
from amlboot.soc import PROFILES, Profile, detect
from amlboot.transport import ProtocolError

# g12_stage.S, linked at 0xfffa1000
COPIER = bytes.fromhex(
    "00060010010040b9020440b9a3070010040080d29f0002eba200005465686438"
    "2568243884040091fbffff179f3f03d5040080d2060080529f0002ebe2000054"
    "6568643827686438bf00076bc604861a84040091f9ffff17060800b985e88952"
    "c5a9a872050c00b99f3f03d5c0035fd6"
)
PARAMS = 0xC0  # copier parameters: offset in the payload (g12_stage.S)
DATA = 0x100  # the data to copy: offset in the payload
CHUNK = G12_PAYLOAD_SIZE - DATA  # data per copier run
DONE = 0x454E4F44  # "DONE", the copier's last write


def _outside(profile: Profile, addr: int, length: int) -> bool:
    if profile.window is None:
        return False
    start, end = profile.window
    return not (start <= addr and addr + length <= end)


def write(dev: Device, addr: int, data: bytes, profile: Profile | None = None, block: int | None = None) -> None:
    """Write `data` at `addr` the way the ROM of `profile`'s family takes it.

    Outside the family's image window the write is staged, in the copier's own transfers whatever
    `block`. Otherwise it is WR_LARGE_MEM in `block`-byte blocks, or WRITE_MEM without `block`.
    Without `profile`, the family is detected, at the cost of an IDENTIFY, only when some family
    would stage this write.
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
        # differ and done start as values the copier never reports
        struct.pack_into("<IIII", payload, PARAMS, addr + off, len(chunk), 0xFFFFFFFF, 0)
        dev.write_large(start, g12_image(bytes(payload) + chunk), block=BLOCK)
        dev.run(start, wait=True)
        _, _, differ, done = struct.unpack("<IIII", dev.read_mem(params, 16))
        if done != DONE or differ:
            raise ProtocolError(
                f"staged write at {addr + off:#x}: " + (f"{differ} bytes differ" if done == DONE else "copier did not finish")
            )
