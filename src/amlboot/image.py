# SPDX-License-Identifier: Apache-2.0 OR MIT
"""The bootloader image: a plain `u-boot.bin` from the FIP build."""

from amlboot.usb import Error

GX_BL2_SIZE = 0xC000
AML_MAGIC = b"@AML"
AML_MAGIC_OFFSET = 0x10


def split_gx(image: bytes) -> tuple[bytes, bytes]:
    """Return the BL2 and FIP parts of a GX `u-boot.bin`, after checking it is one."""
    if image[AML_MAGIC_OFFSET : AML_MAGIC_OFFSET + 4] != AML_MAGIC:
        raise Error("not an Amlogic boot image: no @AML header")
    if len(image) <= GX_BL2_SIZE:
        raise Error(f"image too small: {len(image):#x} bytes, BL2 alone is {GX_BL2_SIZE:#x}")
    return image[:GX_BL2_SIZE], image[GX_BL2_SIZE:]
