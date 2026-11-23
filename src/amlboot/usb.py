# SPDX-License-Identifier: Apache-2.0 OR MIT
"""USB access to an Amlogic SoC in USB boot mode, and the protocol primitives."""

import errno
import logging
import struct
import time
from dataclasses import dataclass

import usb.core
import usb.util

log = logging.getLogger(__name__)

VENDOR_ID = 0x1B8E

_OUT = 0x40  # vendor request, host to device
_IN = 0xC0  # vendor request, device to host

REQ_WRITE_MEM = 0x01
REQ_READ_MEM = 0x02
REQ_FILL_MEM = 0x03
REQ_MODIFY_MEM = 0x04
REQ_RUN_IN_ADDR = 0x05
REQ_WRITE_AUX = 0x06
REQ_READ_AUX = 0x07
REQ_WR_LARGE_MEM = 0x11
REQ_RD_LARGE_MEM = 0x12
REQ_IDENTIFY = 0x20
REQ_PASSWORD = 0x35
REQ_GET_AMLC = 0x50
REQ_WRITE_AMLC = 0x60

KEEP_POWER = 0x10
CTRL_MAX = 64
LARGE_MAX_BLOCKS = 0xFFFF
BLOCK = 0x1000  # default block: larger ones misbehave on the G12 ROM (DESIGN.md)
AMLC_BLOCK = 512
AMLC_TRANSFER = 0x10000
AMLC_BULK = 0x4000


class Error(Exception):
    """Base of every amlboot error."""


class NotFound(Error):
    pass


class PermissionDenied(Error):
    pass


class Timeout(Error):
    pass


class ProtocolError(Error):
    pass


def checksum(data: bytes) -> int:
    """Little-endian 32-bit word add-sum; a 1-3 byte tail is zero-extended."""
    tail = len(data) % 4
    if tail:
        data = bytes(data) + bytes(4 - tail)
    words = struct.unpack(f"<{len(data) // 4}I", data)
    return sum(words) & 0xFFFFFFFF


@dataclass(frozen=True)
class Identity:
    rom: tuple[int, int]
    stage: tuple[int, int]
    need_password: bool
    password_ok: bool

    @classmethod
    def from_bytes(cls, raw: bytes) -> "Identity":
        if len(raw) < 6:
            raise ProtocolError(f"short IDENTIFY reply: {raw.hex()}")
        return cls((raw[0], raw[1]), (raw[2], raw[3]), bool(raw[4]), bool(raw[5]))


@dataclass(frozen=True)
class AmlcRequest:
    """A G12 BL2 request for `size` bytes of the image at `offset`."""

    seq: int
    size: int
    offset: int
    no_checksum: bool
    end: bool

    @classmethod
    def from_bytes(cls, raw: bytes) -> "AmlcRequest":
        if len(raw) < 18 or raw[:4] != b"AMLC":
            raise ProtocolError(f"bad AMLC request: {bytes(raw[:18]).hex()}")
        size, offset = struct.unpack_from("<II", raw, 8)
        return cls(raw[4], size, offset, bool(raw[16] & 1), bool(raw[17]))


def _usb_call(fn, *args):
    try:
        return fn(*args)
    except usb.core.USBTimeoutError as e:
        raise Timeout(str(e)) from e
    except usb.core.USBError as e:
        if e.errno == errno.EACCES:
            raise PermissionDenied(f"{e} (check the udev rule for {VENDOR_ID:04x})") from e
        raise ProtocolError(str(e)) from e


def _path(dev) -> str:
    return f"{dev.bus}-{'.'.join(map(str, dev.port_numbers or ()))}"


class Device:
    """One device in USB boot mode.

    `open()` sends IDENTIFY first: at the ROM stage a WR_LARGE_MEM sent as the first
    transaction after enumeration hangs the device.
    """

    def __init__(self, dev, ep_out, ep_in, timeout: float = 10.0):
        self._dev = dev
        self._ep_out = ep_out
        self._ep_in = ep_in
        self.timeout = timeout

    @classmethod
    def open(cls, path: str | None = None, timeout: float = 10.0) -> "Device":
        """Open the device at bus-port `path` (e.g. "1-3"), waiting up to `timeout` s for it.

        Without a path there must be exactly one device.
        """
        deadline = time.monotonic() + timeout
        while True:
            found = list(usb.core.find(find_all=True, idVendor=VENDOR_ID))
            if path is not None:
                found = [d for d in found if _path(d) == path]
            if len(found) > 1:
                raise NotFound(f"several devices, pick one: {', '.join(map(_path, found))}")
            if found or time.monotonic() > deadline:
                break
            time.sleep(0.1)
        if not found:
            raise NotFound(f"no {VENDOR_ID:04x} device" + (f" at {path}" if path else ""))
        dev = found[0]
        cfg = _usb_call(dev.get_active_configuration)
        intf = cfg[(0, 0)]

        def endpoint(direction):
            return usb.util.find_descriptor(
                intf, custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == direction
            )

        device = cls(dev, endpoint(usb.util.ENDPOINT_OUT), endpoint(usb.util.ENDPOINT_IN), timeout)
        log.info("device %s: %s", _path(dev), device.identify())
        return device

    @property
    def _ms(self) -> int:
        return int(self.timeout * 1000)

    def _ctrl_out(self, req: int, value: int, index: int, data: bytes | None = None) -> None:
        log.debug("ctrl out %#04x %#06x %#06x %s", req, value, index, data.hex() if data else "")
        _usb_call(self._dev.ctrl_transfer, _OUT, req, value, index, data, self._ms)

    def _ctrl_in(self, req: int, value: int, index: int, length: int) -> bytes:
        data = bytes(_usb_call(self._dev.ctrl_transfer, _IN, req, value, index, length, self._ms))
        log.debug("ctrl in  %#04x %#06x %#06x %s", req, value, index, data.hex())
        return data

    def _bulk_out(self, data: bytes) -> None:
        _usb_call(self._ep_out.write, data, self._ms)

    def _bulk_in(self, length: int) -> bytes:
        return bytes(_usb_call(self._ep_in.read, length, self._ms))

    def identify(self) -> Identity:
        return Identity.from_bytes(self._ctrl_in(REQ_IDENTIFY, 0, 0, 8))

    def write_mem(self, addr: int, data: bytes) -> None:
        """Write `data` in WRITE_MEM transfers of up to 64 bytes.

        Like WR_LARGE_MEM, WRITE_MEM to an aligned address stores whole 32-bit words: data ending
        inside a word is completed with the bytes the memory already holds there.
        """
        data = self._complete_word(addr, bytes(data))
        for off in range(0, len(data), CTRL_MAX):
            a = addr + off
            self._ctrl_out(REQ_WRITE_MEM, a >> 16, a & 0xFFFF, data[off : off + CTRL_MAX])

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
            out += self._ctrl_in(REQ_READ_MEM, a >> 16, a & 0xFFFF, min(CTRL_MAX, length - off))
        return bytes(out)

    def read_u32(self, addr: int) -> int:
        return struct.unpack("<I", self.read_mem(addr, 4))[0]

    def fill_mem(self, pairs: list[tuple[int, int]]) -> None:
        """Write each (address, 32-bit value) pair."""
        per_transfer = CTRL_MAX // 8
        for i in range(0, len(pairs), per_transfer):
            chunk = pairs[i : i + per_transfer]
            self._ctrl_out(REQ_FILL_MEM, 0, 0, b"".join(struct.pack("<II", a, v) for a, v in chunk))

    def modify_mem(self, op: int, mem: int, data: int = 0, mask: int = 0, mem2: int = 0) -> None:
        """MODIFY_MEM opcode `op` (0-7); see DESIGN.md for each opcode's operation.

        The GXL ROM faults on this request and resets.
        """
        self._ctrl_out(REQ_MODIFY_MEM, op, 0, struct.pack("<IIII", mem, data, mask, mem2))

    def run(self, addr: int, keep_power: bool = True, wait: bool = False) -> None:
        """Jump to `addr`; `keep_power` keeps the USB controller up for the next stage.

        With `wait`, also wait for the code to return to the ROM, up to the transfer timeout. While
        that code runs, nothing services the USB controller: the ROM copes with one request waiting
        for it, but after two or more requests abandoned on timeout and sent again, it never answers
        again. So the wait is a single IDENTIFY, never retried.
        """
        arg = addr | KEEP_POWER if keep_power else addr
        self._ctrl_out(REQ_RUN_IN_ADDR, addr >> 16, addr & 0xFFFF, struct.pack("<I", arg))
        if wait:
            self.identify()

    def write_aux(self, addr: int, value: int) -> None:
        self._ctrl_out(REQ_WRITE_AUX, addr >> 16, addr & 0xFFFF, struct.pack("<I", value))

    def read_aux(self, addr: int) -> int:
        return struct.unpack("<I", self._ctrl_in(REQ_READ_AUX, addr >> 16, addr & 0xFFFF, 4))[0]

    def write_large(self, addr: int, data: bytes, block: int = BLOCK) -> None:
        """Write `data` in bulk blocks of `block` bytes, then the rest as one smaller block.

        The ROM stores whole 32-bit words, so a rest that ends inside a word is completed with the
        bytes the memory already holds there: nothing past `data` changes.
        """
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
            self._ctrl_out(REQ_WR_LARGE_MEM, block, count, struct.pack("<IIII", addr + off, len(chunk), 0, 0))
            for b in range(0, len(chunk), block):
                self._bulk_out(chunk[b : b + block])

    def read_large(self, addr: int, length: int, block: int = BLOCK) -> bytes:
        """Read `length` bytes in bulk blocks of `block` bytes."""
        total = -(-length // block) * block
        step = LARGE_MAX_BLOCKS * block
        out = bytearray()
        for off in range(0, total, step):
            size = min(step, total - off)
            self._ctrl_out(REQ_RD_LARGE_MEM, block, size // block, struct.pack("<IIII", addr + off, size, 0, 0))
            for _ in range(size // block):
                out += self._bulk_in(block)
        return bytes(out[:length])

    def password(self, password: bytes) -> None:
        self._ctrl_out(REQ_PASSWORD, 0, 0, password)

    def get_amlc(self) -> AmlcRequest:
        """Read and acknowledge the next G12 BL2 image request."""
        self._ctrl_out(REQ_GET_AMLC, AMLC_BLOCK, 0)
        req = AmlcRequest.from_bytes(self._bulk_in(AMLC_BLOCK))
        self._bulk_out(b"OKAY" + bytes(12))
        return req

    def write_amlc(self, req: AmlcRequest, data: bytes) -> None:
        """Answer `req` with `data`, then the AMLS trailer carrying its checksum."""
        for off in range(0, len(data), AMLC_TRANSFER):
            self._write_amlc_chunk(off, data[off : off + AMLC_TRANSFER])
        csum = 0 if req.no_checksum else checksum(data)
        amls = struct.pack("<4sB3xII", b"AMLS", req.seq, csum, 0) + data[16:AMLC_BLOCK]
        self._write_amlc_chunk(req.offset, amls)

    def _write_amlc_chunk(self, offset: int, data: bytes) -> None:
        self._ctrl_out(REQ_WRITE_AMLC, offset // AMLC_BLOCK, len(data) - 1)
        for off in range(0, len(data), AMLC_BULK):
            self._bulk_out(data[off : off + AMLC_BULK])
        ack = self._bulk_in(16)
        if ack[:4] != b"OKAY":
            raise ProtocolError(f"AMLC write not acknowledged: {ack.hex()}")
