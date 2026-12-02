# SPDX-License-Identifier: Apache-2.0 OR MIT
"""The BootROM USB requests, as methods of a device in USB boot mode."""

import logging
import struct
from dataclasses import dataclass

from amlusb.transport import Error, ProtocolError, Transport

log = logging.getLogger(__name__)

REQ_WRITE_MEM		= 0x01
REQ_READ_MEM		= 0x02
REQ_FILL_MEM		= 0x03
REQ_MODIFY_MEM		= 0x04
REQ_RUN_IN_ADDR		= 0x05
REQ_WRITE_AUX		= 0x06
REQ_READ_AUX		= 0x07
REQ_WR_LARGE_MEM	= 0x11
REQ_RD_LARGE_MEM	= 0x12
REQ_IDENTIFY		= 0x20
REQ_PASSWORD		= 0x35

KEEP_POWER		= 0x10		# RUN_IN_ADDR address bit: keep the USB controller powered for the next stage
CTRL_MAX		= 64		# data of one READ_MEM, WRITE_MEM or FILL_MEM transfer
LARGE_MAX_BLOCKS	= 0xFFFF	# WR/RD_LARGE_MEM carry the block count in the 16-bit wIndex
BLOCK			= 0x1000	# default WR/RD_LARGE_MEM block: larger ones misbehave on the G12 ROM (README.md)
IDENTIFY_LEN		= 8		# IDENTIFY reply; bytes 6-7 are not decoded, their meaning is not known
STAGE_ROM		= (0, 0)	# IDENTIFY stage while the BootROM serves USB
STAGE_GX_BL2		= (0, 8)	# IDENTIFY stage once Amlogic's GX BL2 serves USB


@dataclass(frozen=True)
class Identity:
    rom: tuple[int, int]
    stage: tuple[int, int]
    need_password: bool
    password_ok: bool

    @classmethod
    def from_bytes(cls, raw: bytes) -> "Identity":
        if len(raw) < 6:  # the decoded bytes
            raise ProtocolError(f"short IDENTIFY reply: {raw.hex()}")
        return cls((raw[0], raw[1]), (raw[2], raw[3]), bool(raw[4]), bool(raw[5]))


def _check_block(block: int, write: bool) -> None:
    # the block size goes in the 16-bit wValue; the ROM stores whole words, so a write block that
    # is not a multiple of 4 would write past its end
    if not 0 < block <= 0xFFFF:
        raise Error(f"block size {block:#x}: must be at most 0xffff")
    if write and block % 4:
        raise Error(f"block size {block:#x}: must be a multiple of 4")


class Device(Transport):
    """One device in USB boot mode.

    `open()` sends IDENTIFY first: at the ROM stage a WR_LARGE_MEM sent as the first
    transaction after enumeration hangs the device.
    """

    @classmethod
    def open(cls, path: str | None = None, timeout: float = 10.0) -> "Device":
        device = super().open(path, timeout)
        log.info("device %s: %s", device.path, device.identify())
        return device

    def identify(self) -> Identity:
        return Identity.from_bytes(self.ctrl_in(REQ_IDENTIFY, 0, 0, IDENTIFY_LEN))

    def write_mem(self, addr: int, data: bytes) -> None:
        """Write `data` in WRITE_MEM transfers of up to 64 bytes.

        Like WR_LARGE_MEM, WRITE_MEM to an aligned address stores whole 32-bit words: data ending
        inside a word is completed with the bytes the memory already holds there.
        """
        data = self._complete_word(addr, bytes(data))
        for off in range(0, len(data), CTRL_MAX):
            a = addr + off
            self.ctrl_out(REQ_WRITE_MEM, a >> 16, a & 0xFFFF, data[off : off + CTRL_MAX])

    def _complete_word(self, addr: int, data: bytes) -> bytes:
        """`data`, extended to the end of its last 32-bit word with the current memory content."""
        end = addr + len(data)
        if not data or not end % 4:
            return data
        return data + self.read_mem(end & ~3, 4)[end % 4 :]

    def read_mem(self, addr: int, length: int) -> bytes:
        out = bytearray()
        for off in range(0, length, CTRL_MAX):
            a = addr + off
            want = min(CTRL_MAX, length - off)
            part = self.ctrl_in(REQ_READ_MEM, a >> 16, a & 0xFFFF, want)
            if len(part) != want:
                raise ProtocolError(f"short READ_MEM at {a:#x}: {len(part)} of {want} bytes")
            out += part
        return bytes(out)

    def read_u32(self, addr: int) -> int:
        return struct.unpack("<I", self.read_mem(addr, 4))[0]

    def fill_mem(self, pairs: list[tuple[int, int]]) -> None:
        """Write each (address, 32-bit value) pair."""
        per_transfer = CTRL_MAX // 8
        for i in range(0, len(pairs), per_transfer):
            chunk = pairs[i : i + per_transfer]
            self.ctrl_out(REQ_FILL_MEM, 0, 0, b"".join(struct.pack("<II", a, v) for a, v in chunk))

    def modify_mem(self, op: int, mem: int, data: int = 0, mask: int = 0, mem2: int = 0) -> None:
        """MODIFY_MEM opcode `op` (0-7); see README.md for each opcode's operation.

        The GXL ROM faults on this request and resets.
        """
        self.ctrl_out(REQ_MODIFY_MEM, op, 0, struct.pack("<IIII", mem, data, mask, mem2))

    def run(self, addr: int, keep_power: bool = True, wait: bool = False) -> None:
        """Jump to `addr`; `keep_power` keeps the USB controller up for the next stage.

        With `wait`, also wait for the code to return to the ROM, up to the transfer timeout. While
        that code runs, nothing services the USB controller: the ROM copes with one request waiting
        for it, but after two or more requests abandoned on timeout and sent again, it never answers
        again. So the wait is a single IDENTIFY, never retried.
        """
        arg = addr | KEEP_POWER if keep_power else addr
        self.ctrl_out(REQ_RUN_IN_ADDR, addr >> 16, addr & 0xFFFF, struct.pack("<I", arg))
        if wait:
            self.identify()

    def write_aux(self, addr: int, value: int) -> None:
        self.ctrl_out(REQ_WRITE_AUX, addr >> 16, addr & 0xFFFF, struct.pack("<I", value))

    def read_aux(self, addr: int) -> int:
        return struct.unpack("<I", self.ctrl_in(REQ_READ_AUX, addr >> 16, addr & 0xFFFF, 4))[0]

    def write_large(self, addr: int, data: bytes, block: int = BLOCK) -> None:
        """Write `data` in bulk blocks of `block` bytes, then the rest as one smaller block.

        The ROM stores whole 32-bit words, so a rest that ends inside a word is completed with the
        bytes the memory already holds there: nothing past `data` changes.
        """
        _check_block(block, write=True)
        data = bytes(data)
        full = len(data) - len(data) % block
        if full:
            self._write_large(addr, data[:full], block)
        rest = self._complete_word(addr + full, data[full:])
        if rest:
            self._write_large(addr + full, rest, len(rest))

    def _write_large(self, addr: int, data: bytes, block: int) -> None:
        step = LARGE_MAX_BLOCKS * block
        for off in range(0, len(data), step):
            chunk = data[off : off + step]
            count = len(chunk) // block
            self.ctrl_out(REQ_WR_LARGE_MEM, block, count, struct.pack("<IIII", addr + off, len(chunk), 0, 0))
            for b in range(0, len(chunk), block):
                self.bulk_out(chunk[b : b + block])

    def read_large(self, addr: int, length: int, block: int = BLOCK) -> bytes:
        """Read `length` bytes in bulk blocks of `block` bytes."""
        _check_block(block, write=False)
        total = -(-length // block) * block
        step = LARGE_MAX_BLOCKS * block
        out = bytearray()
        for off in range(0, total, step):
            size = min(step, total - off)
            self.ctrl_out(REQ_RD_LARGE_MEM, block, size // block, struct.pack("<IIII", addr + off, size, 0, 0))
            for _ in range(size // block):
                chunk = self.bulk_in(block)
                if len(chunk) != block:
                    raise ProtocolError(f"short RD_LARGE_MEM block: {len(chunk)} of {block} bytes")
                out += chunk
        return bytes(out[:length])

    def password(self, password: bytes) -> None:
        self.ctrl_out(REQ_PASSWORD, 0, 0, password)
