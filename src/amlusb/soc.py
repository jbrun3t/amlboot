# SPDX-License-Identifier: Apache-2.0 OR MIT
"""SoC families: where each loads its boot image, what its BL2 takes, and family detection."""

from dataclasses import dataclass

from amlusb.rom import Device
from amlusb.transport import Error


@dataclass(frozen=True)
class ParamBlockBl2:
    """Amlogic's GX BL2: the first `size` bytes of u-boot.bin; it takes commands as parameter
    blocks at `param_addr` and boots the FIP, the rest of u-boot.bin, written at `uboot_addr`.

    A `resident` BL2 keeps the USB link after its first run (IDENTIFY then reports stage 0.8) and
    takes each block on a RUN at `param_addr`. The AXG one is not: each run of the image
    processes the block it finds and returns to the BootROM."""

    size: int
    param_addr: int
    uboot_addr: int
    resident: bool = True


@dataclass(frozen=True)
class AmlcBl2:
    """Amlogic's G12 BL2: the first `size` bytes of u-boot.bin; it pulls the rest with AMLC
    requests."""

    size: int


@dataclass(frozen=True)
class Spl:
    """What the U-Boot SPL flow (boot.spl_boot) needs: the default DRAM address of the FIT, and the
    DDR firmware area of the U-Boot image, which the SPL takes from SRAM, as (image offset, SRAM
    address, size)."""

    fit_addr: int
    firmware: tuple[int, int, int] | None = None


@dataclass(frozen=True)
class Profile:
    """A SoC family. The ROM loads its boot image at `bl2_addr` and runs it there.

    `window` is the ROM's image window: writes outside it are staged (amlusb.stage). Without
    one, every write is direct.
    """

    name: str
    bl2_addr: int
    bl2: ParamBlockBl2 | AmlcBl2
    window: tuple[int, int] | None = None
    spl: Spl | None = None


PROFILES = {
    "gx": Profile(
        "gx", 0xD9000000, ParamBlockBl2(0xC000, 0xD900C000, 0x0200C000),
        spl=Spl(0x20000000),
    ),
    "axg": Profile(
        "axg", 0xFFFC0000, ParamBlockBl2(0xC000, 0xFFFCC000, 0x0200C000, resident=False),
        spl=Spl(0x20000000),
    ),
    "g12": Profile(
        "g12", 0xFFFA0000, AmlcBl2(0x10000), window=(0xFFFA0000, 0xFFFB0000),
        spl=Spl(0x20000000, firmware=(0x10000, 0xFFFC0000, 0x1C000)),
    ),
}


def detect(dev: Device) -> Profile:
    """The family of `dev`, from its ROM version: 2.x is GX (GXBB 2.0, GXL 2.2 and 2.4), 3.0 is
    AXG, 3.2 is G12 (G12B, SM1).

    The G12A ROM version is not known.
    """
    rom = dev.identify().rom
    if rom[0] == 2:
        return PROFILES["gx"]
    if rom == (3, 0):
        return PROFILES["axg"]
    if rom == (3, 2):
        return PROFILES["g12"]
    raise Error(f"ROM {rom[0]}.{rom[1]}: SoC family not known, give it with --soc")
