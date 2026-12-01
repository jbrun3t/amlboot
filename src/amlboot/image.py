# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Boot images: a plain `u-boot.bin` from the FIP build, and the G12 BootROM image format."""

import hashlib
import struct

from amlboot.transport import Error

AML_MAGIC = b"@AML"
AML_MAGIC_OFFSET = 0x10

G12_IMAGE_SIZE = 0x10000
G12_PAYLOAD_OFFSET = 0x1000
G12_PAYLOAD_SIZE = 0xF000
_HEADER_SIZE = 0x40
_DIGEST_SIZE = 0x200  # the digest region; the SHA-256 is its first 32 bytes


def split_gx(image: bytes, bl2_size: int) -> tuple[bytes, bytes]:
    """Return the BL2 (`bl2_size` bytes) and FIP parts of a GX `u-boot.bin`, after checking it is
    one."""
    if image[AML_MAGIC_OFFSET : AML_MAGIC_OFFSET + 4] != AML_MAGIC:
        raise Error("not an Amlogic boot image: no @AML header")
    if len(image) <= bl2_size:
        raise Error(f"image too small: {len(image):#x} bytes, BL2 alone is {bl2_size:#x}")
    return image[:bl2_size], image[bl2_size:]


def g12_image(payload: bytes) -> bytes:
    """The G12 BootROM image of `payload`, laid out and digested as U-Boot's `mkimage -T amlimage`
    does: header at 0x10, SHA-256 of the header and of everything after the digest, payload at
    0x1000 (run at 0xfffa1000)."""
    if len(payload) > G12_PAYLOAD_SIZE:
        raise Error(f"payload too large: {len(payload):#x} bytes, at most {G12_PAYLOAD_SIZE:#x}")
    # offsets from the header
    digest = _HEADER_SIZE
    data = digest + 32
    key = digest + _DIGEST_SIZE
    payload_at = G12_PAYLOAD_OFFSET - AML_MAGIC_OFFSET
    total = payload_at + G12_PAYLOAD_SIZE
    header = struct.pack(
        "<4sIBBBBI12I",
        AML_MAGIC, total, _HEADER_SIZE, 0, 1, 1, 0,
        0, digest, _DIGEST_SIZE, data,  # sha256 digest
        0, key, payload_at - key,  # key region: padding up to the payload
        total - data,
        0, payload_at, G12_PAYLOAD_SIZE,
        0,
    )
    body = bytearray(total)
    body[:_HEADER_SIZE] = header
    body[payload_at : payload_at + len(payload)] = payload
    body[digest:data] = hashlib.sha256(header + body[data:]).digest()
    return bytes(AML_MAGIC_OFFSET) + bytes(body)
