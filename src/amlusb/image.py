# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Boot images: a plain `u-boot.bin` from the FIP build, U-Boot's `u-boot-meson-with-spl.bin`, and
the G12 BootROM image format."""

import hashlib
import struct

from amlusb.transport import Error

AML_MAGIC		= b"@AML"
AML_MAGIC_OFFSET	= 0x10
FDT_MAGIC		= bytes.fromhex("d00dfeed")  # a FIT is a devicetree blob

G12_IMAGE_SIZE		= 0x10000
G12_PAYLOAD_OFFSET	= 0x1000
G12_PAYLOAD_SIZE	= G12_IMAGE_SIZE - G12_PAYLOAD_OFFSET
_HEADER_SIZE		= 0x40
_DIGEST_SIZE		= 0x200  # the digest region; the SHA-256 is its first 32 bytes


def split_gx(image: bytes, bl2_size: int) -> tuple[bytes, bytes]:
    """Return the BL2 (`bl2_size` bytes) and FIP parts of a GX `u-boot.bin`, after checking it is
    one."""
    if image[AML_MAGIC_OFFSET : AML_MAGIC_OFFSET + 4] != AML_MAGIC:
        raise Error("not an Amlogic boot image: no @AML header")
    if len(image) <= bl2_size:
        raise Error(f"image too small: {len(image):#x} bytes, BL2 alone is {bl2_size:#x}")
    return image[:bl2_size], image[bl2_size:]


def split_spl(image: bytes, spl_size: int, firmware: tuple[int, int, int] | None) -> tuple[bytes, bytes | None, bytes]:
    """The signed SPL, the DDR firmware and the FIT of a u-boot-meson-with-spl.bin. `firmware` is
    `Spl.firmware`; without it the DDR firmware is None."""
    start, fw = spl_size, None
    if firmware:
        offset, _, size = firmware
        fw, start = image[offset : offset + size], offset + size
    # the FIT follows on a 512-byte boundary, where the SPL configuration puts it
    for off in range(start, len(image), 512):
        if image[off : off + 4] == FDT_MAGIC:
            return image[:spl_size], fw, image[off:]
    raise Error("no FIT after the SPL: not a u-boot-meson-with-spl.bin")


def g12_image(payload: bytes) -> bytes:
    """The G12 BootROM image of `payload`, laid out and digested as U-Boot's `mkimage -T amlimage`
    does: header at 0x10, SHA-256 of the header and of everything after the digest, payload at
    0x1000 (run at 0xfffa1000)."""
    if len(payload) > G12_PAYLOAD_SIZE:
        raise Error(f"payload too large: {len(payload):#x} bytes, at most {G12_PAYLOAD_SIZE:#x}")
    # offsets from the header
    digest = _HEADER_SIZE
    digested = digest + 32  # the digest covers the header and everything from here
    key = digest + _DIGEST_SIZE
    payload_at = G12_PAYLOAD_OFFSET - AML_MAGIC_OFFSET
    total = payload_at + G12_PAYLOAD_SIZE
    header = struct.pack(
        "<4sIBBBBI12I",
        AML_MAGIC,
        total,			# total_size
        _HEADER_SIZE,		# header_size
        0,			# root_key_index
        1,			# version_major
        1,			# version_minor
        0,			# padding1
        0,			# digest_type: SHA-256
        digest,			# digest_offset
        _DIGEST_SIZE,		# digest_size
        digested,		# data_offset
        0,			# key_type: the key region is only padding
        key,			# key_offset
        payload_at - key,	# key_size: the padding up to the payload
        total - digested,	# data_size
        0,			# payload_type
        payload_at,		# payload_offset
        G12_PAYLOAD_SIZE,	# payload_size
        0,			# padding2
    )
    body = bytearray(total)
    body[:_HEADER_SIZE] = header
    body[payload_at : payload_at + len(payload)] = payload
    body[digest:digested] = hashlib.sha256(header + body[digested:]).digest()
    return bytes(AML_MAGIC_OFFSET) + bytes(body)
