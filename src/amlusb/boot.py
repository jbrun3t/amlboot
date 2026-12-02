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
from amlusb.image import split_gx
from amlusb.rom import BLOCK, Device
from amlusb.soc import AmlcBl2, ParamBlockBl2, Profile
from amlusb.transport import Error, ProtocolError, Timeout

log = logging.getLogger(__name__)

FDT_MAGIC = bytes.fromhex("d00dfeed")  # a FIT is a devicetree blob


def _poll(what: str, timeout: float, probe):
    """Call `probe` until it returns non-None; USB errors while the device is busy are retried."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            result = probe()
        except Error as e:
            log.debug("%s: %s", what, e)
            result = None
        if result is not None:
            return result
        if time.monotonic() > deadline:
            raise ProtocolError(f"timed out waiting for {what}")
        time.sleep(0.05)


def _block_result(dev: Device, addr: int, timeout: float) -> list[int]:
    """The words of the parameter block at `addr`, once BL2 has processed it."""

    def done():
        words = struct.unpack("<8I", dev.read_mem(addr, PARAM_BLOCK_SIZE))
        return list(words) if words[0] == RESULT_MAGIC and words[3] != STATUS_PENDING else None

    words = _poll("BL2 to process the parameter block", timeout, done)
    if words[3]:
        raise ProtocolError(f"BL2 rejected runType {words[2]:#x}: status {words[3]:#x}")
    return words


def gx_boot(dev: Device, profile: Profile, image: bytes, loads=(), timeout: float = 10.0) -> None:
    """Boot to U-Boot through Amlogic's GX BL2; `loads` are (address, data) written to DRAM before."""
    gx = profile.bl2
    bl2, fip = split_gx(image, gx.size)
    at = dev.identify().stage
    if at != (0, 0):
        raise ProtocolError(f"device is at stage {at[0]}.{at[1]}, not the BootROM")

    log.info("loading BL2 at %#x", profile.bl2_addr)
    dev.write_mem(profile.bl2_addr, bl2)
    dev.write_large(gx.param_addr, param_block(RUN_DDR_INIT), block=PARAM_BLOCK_SIZE)
    dev.run(profile.bl2_addr)
    if gx.resident:
        _poll("BL2 to answer", timeout, lambda: True if dev.identify().stage == (0, 8) else None)
        dev.run(gx.param_addr)
    words = _block_result(dev, gx.param_addr, timeout)
    log.info("DDR initialised: %d MiB", words[6])

    if not gx.resident:
        # back in the BootROM, which checks the image on each run: the first run changed its data
        dev.write_mem(profile.bl2_addr, bl2)
    dev.write_large(gx.param_addr, param_block(RUN_FIP, 1, gx.uboot_addr), block=PARAM_BLOCK_SIZE)
    log.info("loading the FIP at %#x", gx.uboot_addr)
    dev.write_large(gx.uboot_addr, fip)
    for addr, data in loads:
        log.info("loading %d bytes at %#x", len(data), addr)
        stage.write(dev, addr, data, profile, BLOCK)
    log.info("starting U-Boot")
    dev.run(gx.param_addr if gx.resident else profile.bl2_addr)


def g12_boot(dev: Device, profile: Profile, image: bytes, timeout: float = 10.0) -> None:
    """Boot to U-Boot through Amlogic's G12 BL2: it pulls the rest of the image through AMLC
    requests."""
    dev.identify()
    log.info("loading BL2 at %#x", profile.bl2_addr)
    dev.write_large(profile.bl2_addr, image[: profile.bl2.size], block=BLOCK)
    dev.run(profile.bl2_addr)
    req = _poll("the first AMLC request", timeout, lambda: get_amlc(dev))
    while True:
        log.info("AMLC seq %d: %#x bytes at %#x", req.seq, req.size, req.offset)
        write_amlc(dev, req, image[req.offset : req.offset + req.size])
        if req.end:
            return
        req = get_amlc(dev)


def boot(dev: Device, profile: Profile, image: bytes, loads=(), timeout: float = 10.0) -> None:
    """Boot `image`, a plain u-boot.bin, through Amlogic's BL2 in the protocol of `profile`'s BL2."""
    match profile.bl2:
        case ParamBlockBl2():
            gx_boot(dev, profile, image, loads, timeout)
        case AmlcBl2():
            if loads:
                raise Error(f"--load is not supported on {profile.name}")
            g12_boot(dev, profile, image, timeout)


def spl_boot(dev: Device, profile: Profile, image: bytes, fit_addr: int | None = None, loads=()) -> None:
    """Boot `image`, U-Boot's u-boot-meson-with-spl.bin: the signed SPL, on G12 the DDR firmware,
    then the FIT the SPL boots.

    The SPL initialises the DRAM and returns to the BootROM; the FIT goes to DRAM at `fit_addr`
    (default: the family's), `loads` (address, data) with it; then the SPL runs again and boots
    the FIT from RAM. Each step is logged at INFO level with its time.
    """
    if profile.spl is None:
        raise Error(f"no SPL flow for {profile.name}")
    spl = image[: profile.bl2.size]  # the BootROM image
    fit_from = len(spl)
    firmware = None
    if profile.spl.firmware:
        offset, fw_addr, size = profile.spl.firmware
        firmware = image[offset : offset + size]
        fit_from = offset + size
    # the FIT follows on a 512-byte boundary, where the SPL configuration puts it
    fit_at = next((o for o in range(-(-fit_from // 512) * 512, len(image), 512) if image[o : o + 4] == FDT_MAGIC), None)
    if fit_at is None:
        raise Error("no FIT after the SPL: not a u-boot-meson-with-spl.bin")
    fit = image[fit_at:]
    fit_addr = profile.spl.fit_addr if fit_addr is None else fit_addr
    t0 = time.monotonic()

    def step(msg, *args):
        log.info("%7.3f s: " + msg, time.monotonic() - t0, *args)

    if firmware:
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
