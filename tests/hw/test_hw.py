# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Hardware tests on a GX device fresh in BootROM USB mode (`pytest -m hw`).

Tests run in file order and the last one boots the device, so power-cycle it before each
run. AMLBOOT_DEVICE selects the device (bus-port); AMLBOOT_IMAGE is the u-boot.bin to boot.
Not covered: PASSWORD (needs a secured device), MODIFY_MEM (faults the GXL ROM).
"""

import os
import struct
import time

import pytest
import usb.core

from amlboot import boot
from amlboot.soc import PROFILES, detect
from amlboot.usb import VENDOR_ID, Device

pytestmark = pytest.mark.hw

SCRATCH = 0xD9004000  # BL2's SRAM area, unused while the ROM runs


@pytest.fixture(scope="module")
def dev():
    return Device.open(os.environ.get("AMLBOOT_DEVICE"))


def test_rom_stage(dev):
    assert dev.identify().stage == (0, 0)


def test_detect(dev):
    assert detect(dev) is PROFILES["gx"]


def test_write_read_mem(dev):
    data = os.urandom(200)
    dev.write_mem(SCRATCH + 4, data)
    assert dev.read_mem(SCRATCH + 4, 200) == data


def test_write_large(dev):
    data = os.urandom(1000)
    dev.write_large(SCRATCH, data)
    assert dev.read_mem(SCRATCH, 1000) == data


def test_read_large(dev):
    data = os.urandom(256)
    dev.write_mem(SCRATCH, data)
    assert dev.read_large(SCRATCH, 256) == data


def test_fill_mem(dev):
    pairs = [(SCRATCH + 4 * i, 0x11111111 * i) for i in range(10)]
    dev.fill_mem(pairs)
    assert [dev.read_u32(a) for a, _ in pairs] == [v for _, v in pairs]


@pytest.mark.skip(reason="MODIFY_MEM faults the GXL ROM: its handler does a misaligned 64-bit load with the MMU off")
def test_modify_mem(dev):
    pass


def test_aux(dev):
    dev.write_aux(SCRATCH, 0x12345678)
    assert dev.read_aux(SCRATCH) == 0


def test_boot(dev):
    image = open(os.environ["AMLBOOT_IMAGE"], "rb").read()
    boot.boot(dev, PROFILES["gx"], image)
    deadline = time.monotonic() + 10
    while usb.core.find(idVendor=VENDOR_ID) is not None:
        assert time.monotonic() < deadline, "device still on the bus 10 s after starting U-Boot"
        time.sleep(0.2)
