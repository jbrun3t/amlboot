# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Per-family boot addresses, and family detection."""

from dataclasses import dataclass

from amlboot.rom import Device
from amlboot.transport import Error

GX_GP_CFG0 = 0xC8100240
GP_CFG0_USB_BOOT = 0x5


@dataclass(frozen=True)
class Profile:
    """Where a family's BL2 runs and how it takes the rest of the image.

    `flow` is "gx" (parameter blocks) or "g12" (AMLC requests). The parameter block and
    U-Boot addresses only apply to the gx flow.
    """

    name: str
    flow: str
    bl2_addr: int
    param_addr: int = 0
    uboot_addr: int = 0


PROFILES = {
    "gx": Profile("gx", "gx", 0xD9000000, 0xD900C000, 0x0200C000),
    "axg": Profile("axg", "gx", 0xFFFC0000, 0xFFFCC000, 0x0200C000),
    "g12": Profile("g12", "g12", 0xFFFA0000),
}


def detect(dev: Device) -> Profile:
    """Recognise a GX device from its GP_CFG0; other families need an explicit choice."""
    try:
        if dev.read_u32(GX_GP_CFG0) == GP_CFG0_USB_BOOT:
            return PROFILES["gx"]
    except Error:
        pass
    raise Error("SoC family not detected, give it with --soc")
