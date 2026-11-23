# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Boot flows: load BL2 through the BootROM, then feed it the rest of `u-boot.bin`."""

import logging
import struct
import time

from amlboot.image import split_gx
from amlboot.soc import Profile
from amlboot.usb import Device, Error, ProtocolError

log = logging.getLogger(__name__)

PARAM_MAGIC = 0x3412CDAB
RESULT_MAGIC = 0x7856EFAB
PARAM_VERSION = 0x200
RUN_DDR_INIT = 0xC0DF
RUN_FIP = 0xC0E1
STATUS_PENDING = 1

G12_BL2_SIZE = 0x10000


def param_block(run_type: int, arg: int = 0, addr: int = 0) -> bytes:
    """A GX BL2 parameter block: words 0-3 header, word 6 argument, word 7 address.

    The status word starts non-zero so that 0 can only come from BL2.
    """
    return struct.pack("<8I", PARAM_MAGIC, PARAM_VERSION, run_type, STATUS_PENDING, 0, 0, arg, addr)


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


def _run_param_block(dev: Device, addr: int, timeout: float) -> list[int]:
    """RUN the parameter block at `addr` and return its words once BL2 has processed it."""
    dev.run(addr)

    def done():
        words = struct.unpack("<8I", dev.read_mem(addr, 32))
        return list(words) if words[0] == RESULT_MAGIC and words[3] != STATUS_PENDING else None

    words = _poll("BL2 to process the parameter block", timeout, done)
    if words[3]:
        raise ProtocolError(f"BL2 rejected runType {words[2]:#x}: status {words[3]:#x}")
    return words


def gx_boot(dev: Device, profile: Profile, image: bytes, loads=(), timeout: float = 10.0) -> None:
    """Boot a GX-flow SoC to U-Boot; `loads` are (address, data) written to DRAM before."""
    bl2, fip = split_gx(image)
    stage = dev.identify().stage
    if stage != (0, 0):
        raise ProtocolError(f"device is at stage {stage[0]}.{stage[1]}, not the BootROM")

    log.info("loading BL2 at %#x", profile.bl2_addr)
    dev.write_mem(profile.bl2_addr, bl2)
    dev.write_large(profile.param_addr, param_block(RUN_DDR_INIT), block=32)
    dev.run(profile.bl2_addr)
    _poll("BL2 to answer", timeout, lambda: True if dev.identify().stage == (0, 8) else None)

    words = _run_param_block(dev, profile.param_addr, timeout)
    log.info("DDR initialised: %d MiB", words[6])

    dev.write_large(profile.param_addr, param_block(RUN_FIP, 1, profile.uboot_addr), block=32)
    log.info("loading the FIP at %#x", profile.uboot_addr)
    dev.write_large(profile.uboot_addr, fip)
    for addr, data in loads:
        log.info("loading %d bytes at %#x", len(data), addr)
        dev.write_large(addr, data)
    log.info("starting U-Boot")
    dev.run(profile.param_addr)


def g12_boot(dev: Device, profile: Profile, image: bytes, timeout: float = 10.0) -> None:
    """Boot a G12-flow SoC: BL2 pulls the rest of the image through AMLC requests."""
    dev.identify()
    log.info("loading BL2 at %#x", profile.bl2_addr)
    dev.write_large(profile.bl2_addr, image[:G12_BL2_SIZE], block=4096)
    dev.run(profile.bl2_addr)
    req = _poll("the first AMLC request", timeout, dev.get_amlc)
    while True:
        log.info("AMLC seq %d: %#x bytes at %#x", req.seq, req.size, req.offset)
        dev.write_amlc(req, image[req.offset : req.offset + req.size])
        if req.end:
            return
        req = dev.get_amlc()


def boot(dev: Device, profile: Profile, image: bytes, loads=(), timeout: float = 10.0) -> None:
    if profile.flow == "gx":
        gx_boot(dev, profile, image, loads, timeout)
    elif loads:
        raise Error(f"--load is not supported on {profile.name}")
    else:
        g12_boot(dev, profile, image, timeout)
