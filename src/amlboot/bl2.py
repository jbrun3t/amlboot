# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Protocols of Amlogic's BL2 over USB: GX parameter blocks, G12 AMLC image requests."""

import struct
from dataclasses import dataclass

from amlboot.rom import Device
from amlboot.transport import ProtocolError

# GX parameter block words
PARAM_BLOCK_SIZE = 32  # 8 words
PARAM_MAGIC = 0x3412CDAB  # word 0 of a block for BL2
RESULT_MAGIC = 0x7856EFAB  # word 0 once BL2 has run the block
PARAM_VERSION = 0x200  # word 1
RUN_DDR_INIT = 0xC0DF  # runType (word 2): initialise the DRAM, size in MB to word 6
RUN_FIP = 0xC0E1  # runType: boot the FIP at word 7
STATUS_PENDING = 1  # status (word 3) until BL2 sets it: 0 is success

REQ_GET_AMLC = 0x50
REQ_WRITE_AMLC = 0x60

AMLC_BLOCK = 512  # an AMLC request, an AMLS trailer, and the unit of WRITE_AMLC offsets
AMLC_TRANSFER = 0x10000  # most data per WRITE_AMLC: its wIndex holds the length - 1
AMLC_BULK = 0x4000  # bulk OUT size within a WRITE_AMLC; why 16 KiB is not known
AMLC_OKAY = b"OKAY" + bytes(12)  # the 16-byte acknowledgement, of a request and of a WRITE_AMLC


def checksum(data: bytes) -> int:
    """Little-endian 32-bit word add-sum; a 1-3 byte tail is zero-extended."""
    tail = len(data) % 4
    if tail:
        data = bytes(data) + bytes(4 - tail)
    words = struct.unpack(f"<{len(data) // 4}I", data)
    return sum(words) & 0xFFFFFFFF


def param_block(run_type: int, arg: int = 0, addr: int = 0) -> bytes:
    """A GX BL2 parameter block: words 0-3 header, word 6 argument, word 7 address.

    The status word starts non-zero so that 0 can only come from BL2.
    """
    return struct.pack("<8I", PARAM_MAGIC, PARAM_VERSION, run_type, STATUS_PENDING, 0, 0, arg, addr)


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


def get_amlc(dev: Device) -> AmlcRequest:
    """Read and acknowledge the next G12 BL2 image request."""
    dev.ctrl_out(REQ_GET_AMLC, AMLC_BLOCK, 0)
    req = AmlcRequest.from_bytes(dev.bulk_in(AMLC_BLOCK))
    dev.bulk_out(AMLC_OKAY)
    return req


def write_amlc(dev: Device, req: AmlcRequest, data: bytes) -> None:
    """Answer `req` with `data`, then the AMLS trailer carrying its checksum."""
    for off in range(0, len(data), AMLC_TRANSFER):
        _write_amlc_chunk(dev, off, data[off : off + AMLC_TRANSFER])
    csum = 0 if req.no_checksum else checksum(data)
    # The trailer is one AMLC block: magic, the request's seq, checksum, 0, then bytes 16-511 of
    # the data, as other implementations send it; why the data fills it is not known. The
    # data goes at offsets from 0, the trailer at the request's image offset: why is not known.
    amls = struct.pack("<4sB3xII", b"AMLS", req.seq, csum, 0) + data[16:AMLC_BLOCK]
    _write_amlc_chunk(dev, req.offset, amls)


def _write_amlc_chunk(dev: Device, offset: int, data: bytes) -> None:
    dev.ctrl_out(REQ_WRITE_AMLC, offset // AMLC_BLOCK, len(data) - 1)
    for off in range(0, len(data), AMLC_BULK):
        dev.bulk_out(data[off : off + AMLC_BULK])
    ack = dev.bulk_in(len(AMLC_OKAY))
    if ack[:4] != AMLC_OKAY[:4]:
        raise ProtocolError(f"AMLC write not acknowledged: {ack.hex()}")
