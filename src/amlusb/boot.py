# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Boot flows: Amlogic's BL2 and the rest of `u-boot.bin`, or a U-Boot SPL and its FIT, through
the BootROM."""

import logging
import struct
import time

from amlusb import stage
from amlusb.bl2 import (
    PARAM_BLOCK_SIZE, RESULT_MAGIC, RUN_DDR_INIT, RUN_FIP, STATUS_PENDING, get_amlc, param_block, write_amlc,
)
from amlusb.image import split_gx, split_spl
from amlusb.rom import BLOCK, STAGE_GX_BL2, STAGE_ROM, Device
from amlusb.soc import AmlcBl2, ParamBlockBl2, Profile
from amlusb.transport import Error, ProtocolError, Timeout

log = logging.getLogger(__name__)


def _poll(dev: Device, what: str, probe):
    """Call `probe` until it returns a true value, up to the device timeout; USB errors while the
    device is busy are retried."""
    deadline = time.monotonic() + dev.timeout
    while True:
        try:
            result = probe()
        except Error as e:
            log.debug("%s: %s", what, e)
            result = None
        if result:
            return result
        if time.monotonic() > deadline:
            raise Timeout(f"timed out waiting for {what}")
        time.sleep(0.05)


def _block_result(dev: Device, addr: int) -> tuple[int, ...]:
    """The words of the parameter block at `addr`, once BL2 has processed it."""

    def done():
        words = struct.unpack("<8I", dev.read_mem(addr, PARAM_BLOCK_SIZE))
        return words if words[0] == RESULT_MAGIC and words[3] != STATUS_PENDING else None

    words = _poll(dev, "BL2 to process the parameter block", done)
    if words[3]:
        raise ProtocolError(f"BL2 rejected runType {words[2]:#x}: status {words[3]:#x}")
    return words


def _check_rom_stage(dev: Device) -> None:
    at = dev.identify().stage
    if at != STAGE_ROM:
        raise ProtocolError(f"device is at stage {at[0]}.{at[1]}, not the BootROM")


def gx_boot(dev: Device, profile: Profile, image: bytes, loads=()) -> None:
    """Boot to U-Boot through Amlogic's GX BL2; `loads` are (address, data) written to DRAM before
    U-Boot starts."""
    gx = profile.bl2
    bl2, fip = split_gx(image, gx.size)
    _check_rom_stage(dev)

    log.info("loading BL2 at %#x", profile.bl2_addr)
    dev.write_mem(profile.bl2_addr, bl2)
    dev.write_large(gx.param_addr, param_block(RUN_DDR_INIT), block=PARAM_BLOCK_SIZE)
    dev.run(profile.bl2_addr)
    if gx.resident:
        _poll(dev, "BL2 to answer", lambda: dev.identify().stage == STAGE_GX_BL2)
        dev.run(gx.param_addr)
    words = _block_result(dev, gx.param_addr)
    log.info("DDR initialised: %d MiB", words[6])

    if not gx.resident:
        # back in the BootROM, which checks the image on each run: the first run changed its data
        dev.write_mem(profile.bl2_addr, bl2)
    dev.write_large(gx.param_addr, param_block(RUN_FIP, 1, gx.uboot_addr), block=PARAM_BLOCK_SIZE)
    log.info("loading the FIP at %#x", gx.uboot_addr)
    dev.write_large(gx.uboot_addr, fip)
    for addr, data in loads:
        log.info("loading %d bytes at %#x", len(data), addr)
        dev.write_large(addr, data)
    log.info("starting U-Boot")
    dev.run(gx.param_addr if gx.resident else profile.bl2_addr)


def g12_boot(dev: Device, profile: Profile, image: bytes) -> None:
    """Boot to U-Boot through Amlogic's G12 BL2: it pulls the rest of the image through AMLC
    requests."""
    _check_rom_stage(dev)
    log.info("loading BL2 at %#x", profile.bl2_addr)
    dev.write_large(profile.bl2_addr, image[: profile.bl2.size], block=BLOCK)
    dev.run(profile.bl2_addr)
    req = _poll(dev, "the first AMLC request", lambda: get_amlc(dev))
    while True:
        log.info("AMLC seq %d: %#x bytes at %#x", req.seq, req.size, req.offset)
        # a request may end past the end of the image (seen on a VIM3L): send what there is
        data = image[req.offset : req.offset + req.size]
        if not data:
            raise Error(f"image too short: BL2 asks for {req.size:#x} bytes at {req.offset:#x}")
        write_amlc(dev, req, data)
        if req.end:
            return
        req = get_amlc(dev)


def boot(dev: Device, profile: Profile, image: bytes, loads=()) -> None:
    """Boot `image`, a plain u-boot.bin, through Amlogic's BL2 in the protocol of `profile`'s BL2."""
    match profile.bl2:
        case ParamBlockBl2():
            gx_boot(dev, profile, image, loads)
        case AmlcBl2():
            if loads:
                raise Error(f"--load is not supported on {profile.name}")
            g12_boot(dev, profile, image)


def spl_boot(dev: Device, profile: Profile, image: bytes, fit_addr: int | None = None, loads=()) -> None:
    """Boot `image`, U-Boot's u-boot-meson-with-spl.bin: the signed SPL, on G12 the DDR firmware,
    then the FIT the SPL boots.

    The SPL initialises the DRAM and returns to the BootROM; the FIT goes to DRAM at `fit_addr`
    (default: the family's), `loads` (address, data) with it; then the SPL runs again and boots
    the FIT from RAM. Each step is logged at INFO level with its time from the first write.
    """
    # the SPL is the BootROM image, the size of Amlogic's BL2
    spl, firmware, fit = split_spl(image, profile.bl2.size, profile.spl.firmware)
    fit_addr = profile.spl.fit_addr if fit_addr is None else fit_addr
    t0 = time.monotonic()

    def step(msg, *args):
        log.info("%7.3f s: " + msg, time.monotonic() - t0, *args)

    if firmware:
        _, fw_addr, _ = profile.spl.firmware
        stage.write(dev, fw_addr, firmware, profile)
        step("DDR firmware written at %#x", fw_addr)
    stage.write(dev, profile.bl2_addr, spl, profile)
    step("SPL written at %#x (%d bytes)", profile.bl2_addr, len(spl))
    try:
        dev.run(profile.bl2_addr, wait=True)
    except Timeout as e:
        raise Timeout(f"the BootROM did not answer within {dev.timeout} s of the SPL run") from e
    step("SPL returned to the BootROM")
    stage.write(dev, fit_addr, fit, profile, BLOCK)
    step("FIT written at %#x (%d bytes)", fit_addr, len(fit))
    for addr, data in loads:
        stage.write(dev, addr, data, profile, BLOCK)
        step("%d bytes written at %#x", len(data), addr)
    # The G12 ROM checks the image again on this run, and the first run changed its data.
    stage.write(dev, profile.bl2_addr, spl, profile)
    step("SPL written again")
    dev.run(profile.bl2_addr)
    step("SPL run again")
