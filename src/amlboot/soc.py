# SPDX-License-Identifier: Apache-2.0 OR MIT
"""SoC families: where each loads its boot image, what its BL2 takes, and family detection."""

from dataclasses import dataclass

from amlboot.rom import BLOCK, Device
from amlboot.transport import Error


@dataclass(frozen=True)
class ParamBlockBl2:
    """Amlogic's GX BL2: the first `size` bytes of u-boot.bin; it takes commands as parameter
    blocks at `param_addr` and boots the FIP, the rest of u-boot.bin, written at `uboot_addr`."""

    size: int
    param_addr: int
    uboot_addr: int


@dataclass(frozen=True)
class AmlcBl2:
    """Amlogic's G12 BL2: the first `size` bytes of u-boot.bin; it pulls the rest with AMLC
    requests."""

    size: int


@dataclass(frozen=True)
class Spl:
    """What the U-Boot SPL flow (boot.spl_boot) needs: the default DRAM address of the FIT, the
    WR_LARGE_MEM block of the FIT and the other DRAM writes when not staged, and the DDR firmware
    files the SPL takes from SRAM, as (address, file name)."""

    fit_addr: int
    block: int
    firmware: tuple[tuple[int, str], ...] = ()


@dataclass(frozen=True)
class Profile:
    """A SoC family. The ROM loads its boot image at `bl2_addr` and runs it there.

    `window` is the ROM's image window: writes outside it are staged (amlboot.stage). Without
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
        spl=Spl(0x20000000, block=64),
    ),
    "axg": Profile("axg", 0xFFFC0000, ParamBlockBl2(0xC000, 0xFFFCC000, 0x0200C000)),
    "g12": Profile(
        "g12", 0xFFFA0000, AmlcBl2(0x10000), window=(0xFFFA0000, 0xFFFB0000),
        spl=Spl(0x20000000, block=BLOCK, firmware=(
            (0xFFFC0000, "lpddr4_1d.fw"),
            (0xFFFCC100, "lpddr4_2d.fw"),
            (0xFFFD8200, "piei.fw"),
        )),
    ),
}


def detect(dev: Device) -> Profile:
    """The family of `dev`, from its ROM version: 2.x is GX (GXBB 2.0, GXL 2.2 and 2.4), 3.2 is
    G12 (G12B, SM1).

    The G12A and AXG ROM versions are not known: an AXG reporting 2.x or 3.2 would be taken for
    GX or G12, whose addresses are not AXG's. Give AXG explicitly.
    """
    rom = dev.identify().rom
    if rom[0] == 2:
        return PROFILES["gx"]
    if rom == (3, 2):
        return PROFILES["g12"]
    raise Error(f"ROM {rom[0]}.{rom[1]}: SoC family not known, give it with --soc")
