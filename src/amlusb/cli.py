# SPDX-License-Identifier: Apache-2.0 OR MIT
"""The `amlusb` command line."""

import logging
import sys

import click

from amlusb import acs as acs_mod
from amlusb import boot as boot_mod
from amlusb import stage, usb
from amlusb.soc import PROFILES, detect
from amlusb.usb import Device, Error


class _Int(click.ParamType):
    name = "int"

    def convert(self, value, param, ctx):
        if isinstance(value, int):
            return value
        try:
            return int(value, 0)
        except ValueError:
            self.fail(f"{value!r} is not a number", param, ctx)


INT = _Int()


class _Load(click.ParamType):
    name = "ADDR:FILE"

    def convert(self, value, param, ctx):
        addr, sep, path = value.partition(":")
        if not sep:
            self.fail(f"{value!r} is not ADDR:FILE", param, ctx)
        with open(path, "rb") as f:
            return INT.convert(addr, param, ctx), f.read()


class _Group(click.Group):
    def invoke(self, ctx):
        try:
            return super().invoke(ctx)
        except Error as e:
            raise click.ClickException(str(e)) from e


@click.group(cls=_Group)
@click.option("--device", metavar="BUS-PORT", help="USB path of the device, e.g. 1-3.")
@click.option("--timeout", type=float, default=10.0, show_default=True, help="Seconds per transfer and to find the device.")
@click.option("-v", "--verbose", count=True, help="-v: progress, -vv: every transfer.")
@click.pass_context
def main(ctx, device, timeout, verbose):
    """Talk to an Amlogic SoC in USB boot mode."""
    level = {0: logging.WARNING, 1: logging.INFO}.get(verbose, logging.DEBUG)
    logging.basicConfig(level=level, format="%(name)s: %(message)s")
    ctx.obj = lambda: Device.open(device, timeout)


@main.command()
@click.pass_obj
def identify(open_device):
    """Print the ROM version and boot stage."""
    i = open_device().identify()
    click.echo(f"ROM {i.rom[0]}.{i.rom[1]}, stage {i.stage[0]}.{i.stage[1]}")
    click.echo(f"password: {'required' if i.need_password else 'not required'}, {'ok' if i.password_ok else 'not ok'}")


@main.command()
@click.argument("addr", type=INT)
@click.argument("length", type=INT)
@click.option("--large", is_flag=True, help="Use RD_LARGE_MEM bulk blocks instead of 64 B READ_MEM transfers.")
@click.option("--block", type=INT, default=usb.BLOCK, show_default=True,
              help="With --large: bulk block size; up to BLOCK-1 bytes past LENGTH are read and dropped.")
@click.pass_obj
def read(open_device, addr, length, large, block):
    """Write LENGTH bytes of memory at ADDR to the standard output, as they are."""
    dev = open_device()
    data = dev.read_large(addr, length, block) if large else dev.read_mem(addr, length)
    sys.stdout.buffer.write(data)


@main.command()
@click.argument("addr", type=INT)
@click.argument("file", type=click.File("rb"))
@click.option("--large", is_flag=True, help="Use WR_LARGE_MEM bulk blocks instead of 64 B WRITE_MEM transfers.")
@click.option("--block", type=INT, default=usb.BLOCK, show_default=True,
              help="With --large: bulk block size; the end of FILE goes as one smaller block.")
@click.option("--soc", type=click.Choice(sorted(PROFILES)),
              help="SoC family; detected from the ROM version when omitted and the write may be staged.")
@click.pass_obj
def write(open_device, addr, file, large, block, soc):
    """Write FILE to memory at ADDR.

    On a G12 ROM, outside its image window, the write is staged (see amlusb.stage) and --large
    and --block do not apply.
    """
    stage.write(open_device(), addr, file.read(), PROFILES[soc] if soc else None, block if large else None)


@main.command()
@click.argument("addr", type=INT)
@click.option("--keep-power/--no-keep-power", default=True, show_default=True, help="Keep USB powered across the jump.")
@click.option("--wait", is_flag=True, help="Wait, up to --timeout, for the code to return to the ROM.")
@click.pass_obj
def run(open_device, addr, keep_power, wait):
    """Jump to ADDR."""
    open_device().run(addr, keep_power, wait)


@main.command()
@click.argument("image", type=click.File("rb"))
@click.option("--soc", type=click.Choice(sorted(PROFILES)), help="SoC family; detected from the ROM version when omitted (GX, G12).")
@click.option("--load", "loads", type=_Load(), multiple=True, help="Also write FILE to DRAM at ADDR before U-Boot starts.")
@click.pass_obj
def boot(open_device, image, soc, loads):
    """Boot IMAGE (a plain u-boot.bin) to U-Boot."""
    dev = open_device()
    profile = PROFILES[soc] if soc else detect(dev)
    boot_mod.boot(dev, profile, image.read(), loads)


@main.command()
@click.argument("image", type=click.File("rb"))
@click.option("--fit-addr", type=INT, help="DRAM address of the FIT; default: the family's, 0x20000000.")
@click.option("--load", "loads", type=_Load(), multiple=True, help="Also write FILE to DRAM at ADDR, after the FIT.")
@click.option("--soc", type=click.Choice(sorted(PROFILES)), help="SoC family; detected from the ROM version when omitted (GX, G12).")
@click.pass_obj
def spl(open_device, image, fit_addr, loads, soc):
    """Boot IMAGE, U-Boot's u-boot-meson-with-spl.bin, through its SPL.

    The SPL initialises the DRAM and returns to the BootROM; the FIT of IMAGE is written to DRAM,
    then the SPL runs again and boots it from RAM. -v logs each step with its time.
    """
    dev = open_device()
    profile = PROFILES[soc] if soc else detect(dev)
    boot_mod.spl_boot(dev, profile, image.read(), fit_addr, loads)


@main.group()
def acs():
    """Amlogic board configuration (acs.bin), offline."""


@acs.command()
@click.argument("file", type=click.File("rb"))
@click.option("--hw-id", type=INT, default=0, show_default=True,
              help="What the board's hardware ID (bl2r_ flag 0x82 bits) reads; selects its writes.")
@click.option("--entry", type=INT, default=None,
              help="DRAM settings from the ddrs_ entry N, counted from 1 as Amlogic's BL2 prints "
                   "it (\"Cfg ... cur: N\"); default: the first LPDDR4 entry.")
def dump(file, hw_id, entry):
    """Write the U-Boot SPL board data of a G12 acs.bin, as a devicetree fragment."""
    click.echo(acs_mod.g12_dts(file.read(), hw_id, entry), nl=False)
