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

from amlboot.image import G12_PAYLOAD_SIZE, g12_image
from amlboot.rom import Device
from amlboot.transport import ProtocolError

WINDOW = 0xFFFA0000
WINDOW_END = 0xFFFB0000
_CODE = 0xFFFA1000

# g12_stage.S, linked at 0xfffa1000
COPIER = bytes.fromhex(
    "00060010010040b9020440b9a3070010040080d29f0002eba200005465686438"
    "2568243884040091fbffff179f3f03d5040080d2060080529f0002ebe2000054"
    "6568643827686438bf00076bc604861a84040091f9ffff17060800b985e88952"
    "c5a9a872050c00b99f3f03d5c0035fd6"
)
PARAMS = 0xC0
DATA = 0x100
CHUNK = G12_PAYLOAD_SIZE - DATA
DONE = 0x454E4F44
# ROM 3.2 on G12B and SM1, 2.x on GX. AXG's ROM version is not known: if it also reports 3.x, its
# writes would be staged through the G12 window, which is not AXG's (its BL2 runs at 0xfffc0000).
G12_ROM_MAJOR = 3


def staged(dev: Device, addr: int, length: int) -> bool:
    """Whether a write of `length` bytes at `addr` goes through the copier: on a G12 ROM, outside
    the image window."""
    in_window = WINDOW <= addr and addr + length <= WINDOW_END
    return not in_window and dev.identify().rom[0] == G12_ROM_MAJOR


def write_staged(dev: Device, addr: int, data: bytes) -> None:
    """Write `data` at `addr`, a chunk per ROM run of the copier.

    The window holds the copier image while it runs, so `addr` must lie outside it.
    """
    data = bytes(data)
    if addr < WINDOW_END and addr + len(data) > WINDOW:
        raise ProtocolError(f"staged write {addr:#x}+{len(data):#x} overlaps the image window")
    for off in range(0, len(data), CHUNK):
        chunk = data[off : off + CHUNK]
        payload = bytearray(COPIER.ljust(DATA, b"\0"))
        struct.pack_into("<IIII", payload, PARAMS, addr + off, len(chunk), 0xFFFFFFFF, 0)
        dev.write_large(WINDOW, g12_image(bytes(payload) + chunk), block=4096)
        dev.run(WINDOW, wait=True)
        _, _, differ, done = struct.unpack("<IIII", dev.read_mem(_CODE + PARAMS, 16))
        if done != DONE or differ:
            raise ProtocolError(
                f"staged write at {addr + off:#x}: " + (f"{differ} bytes differ" if done == DONE else "copier did not finish")
            )
