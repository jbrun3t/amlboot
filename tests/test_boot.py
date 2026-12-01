# SPDX-License-Identifier: Apache-2.0 OR MIT
import struct

import pytest

from amlboot import bl2, boot, rom, stage, usb
from amlboot.image import split_gx
from amlboot.soc import PROFILES, detect
from fake import FakeUsb

GX_BL2_SIZE = PROFILES["gx"].bl2.size


def gx_image(fip_size=0x1000):
    bl2 = bytearray(GX_BL2_SIZE)
    bl2[0x10:0x14] = b"@AML"
    return bytes(bl2) + b"\x5a" * fip_size


def test_param_blocks():
    # Field layout from the BL2 handler; these exact blocks boot the potato.
    assert bl2.param_block(bl2.RUN_DDR_INIT) == struct.pack(
        "<8I", 0x3412CDAB, 0x200, 0xC0DF, 1, 0, 0, 0, 0
    )
    assert bl2.param_block(bl2.RUN_FIP, 1, 0x0200C000) == struct.pack(
        "<8I", 0x3412CDAB, 0x200, 0xC0E1, 1, 0, 0, 1, 0x0200C000
    )


def test_split_gx():
    image = gx_image()
    assert split_gx(image, GX_BL2_SIZE) == (image[:GX_BL2_SIZE], image[GX_BL2_SIZE:])
    with pytest.raises(usb.Error, match="@AML"):
        split_gx(bytes(len(image)), GX_BL2_SIZE)
    with pytest.raises(usb.Error, match="too small"):
        split_gx(image[:GX_BL2_SIZE], GX_BL2_SIZE)


def test_gx_boot_sequence():
    fake = FakeUsb()
    profile = PROFILES["gx"]
    image = gx_image()
    payload = b"script"
    boot.boot(fake.device(), profile, image, [(0x08000000, payload)])

    assert fake.ran == [profile.bl2_addr, profile.bl2.param_addr, profile.bl2.param_addr]
    assert fake.peek(profile.bl2_addr, GX_BL2_SIZE) == image[:GX_BL2_SIZE]
    assert fake.peek(profile.bl2.uboot_addr, 0x1000) == image[GX_BL2_SIZE:]
    assert fake.peek(0x08000000, len(payload)) == payload
    block = struct.unpack("<8I", fake.peek(profile.bl2.param_addr, 32))
    assert block[2] == bl2.RUN_FIP and block[7] == profile.bl2.uboot_addr

    # The DDR-init block is written before BL2 starts; the run-FIP block only after DDR init.
    kinds = []
    for e in fake.log:
        if e[0] == "ctrl out" and e[1] == rom.REQ_RUN_IN_ADDR:
            kinds.append("run")
        elif e[0] == "ctrl out" and e[1] == rom.REQ_WR_LARGE_MEM:
            kinds.append(hex(struct.unpack("<I", e[4][:4])[0]))
    assert kinds == ["0xd900c000", "run", "run", "0xd900c000", "0x200c000", "0x8000000", "run"]


def test_gx_boot_refuses_a_device_past_the_rom():
    fake = FakeUsb()
    fake.stage = (0, 8)
    with pytest.raises(usb.ProtocolError, match="stage 0.8"):
        boot.boot(fake.device(), PROFILES["gx"], gx_image())


def test_gx_boot_reports_a_bl2_error():
    fake = FakeUsb()
    original = fake.on_run

    def ddr_fails(addr):
        original(addr)
        if addr == PROFILES["gx"].bl2.param_addr:
            words = list(struct.unpack("<8I", fake.peek(addr, 32)))
            words[3] = 0xE5
            fake.poke(addr, struct.pack("<8I", *words))

    fake.on_run = ddr_fails
    with pytest.raises(usb.ProtocolError, match="status 0xe5"):
        boot.boot(fake.device(), PROFILES["gx"], gx_image())


def test_g12_boot_serves_requests_until_end():
    fake = FakeUsb(bl2_addr=PROFILES["g12"].bl2_addr)
    image = bytes(range(256)) * 0x200
    okay = b"OKAY" + bytes(12)

    def amlc(seq, size, offset, end):
        return b"AMLC" + struct.pack("<IIIBB", seq, size, offset, 0, end).ljust(508, b"\0")

    fake.bulk_in = [amlc(0, 0x8000, 0x10000, 0), okay, okay, amlc(1, 0x4000, 0x18000, 1), okay, okay]
    boot.boot(fake.device(), PROFILES["g12"], image)
    assert fake.ran == [PROFILES["g12"].bl2_addr]
    assert fake.peek(PROFILES["g12"].bl2_addr, 0x10000) == image[:0x10000]
    assert fake.bulk_in == []


def test_g12_rejects_loads():
    with pytest.raises(usb.Error, match="--load"):
        boot.boot(FakeUsb().device(), PROFILES["g12"], b"", [(0, b"x")])


def test_detect():
    fake = FakeUsb()
    assert detect(fake.device()) is PROFILES["gx"]
    fake.rom = (3, 2)
    assert detect(fake.device()) is PROFILES["g12"]
    fake.rom = (3, 1)
    with pytest.raises(usb.Error, match="--soc"):
        detect(fake.device())


def transfers(fake):
    """The requests sent, a WRITE_MEM split in several transfers counting once."""
    out = []
    for e in fake.log:
        if e[0] == "ctrl out" and e[1] == rom.REQ_WRITE_MEM:
            if not out or out[-1][0] != "write":
                out.append(("write", e[2] << 16 | e[3]))
        elif e[0] == "ctrl out" and e[1] == rom.REQ_RUN_IN_ADDR:
            out.append(("run", e[2] << 16 | e[3]))
        elif e[0] == "ctrl out" and e[1] == rom.REQ_WR_LARGE_MEM:
            out.append(("large", struct.unpack("<I", e[4][:4])[0], e[2]))
        elif e[0] == "ctrl in" and e[1] == rom.REQ_IDENTIFY:
            out.append(("identify",))
    return out


def test_spl_boot_gx():
    fake = FakeUsb()
    gx = PROFILES["gx"]
    spl, fit, script = bytes(range(256)) * 0x20, b"\x5a" * 0x1001, b"boot"
    boot.spl_boot(fake.device(), gx, spl, fit, loads=[(0x08000000, script)])

    assert transfers(fake) == [
        ("write", gx.bl2_addr),
        ("run", gx.bl2_addr), ("identify",),  # a single IDENTIFY waits for the SPL
        ("large", 0x20000000, 64),
        ("large", 0x20001000, 4),  # the rest of the FIT, completed to a word
        ("large", 0x08000000, 4),
        ("write", gx.bl2_addr),
        ("run", gx.bl2_addr),
    ]
    assert fake.peek(0x20000000, len(fit)) == fit
    assert fake.peek(0x08000000, len(script)) == script


def test_spl_boot_g12(tmp_path):
    g12 = PROFILES["g12"]
    fake = FakeUsb(bl2_addr=g12.bl2_addr)
    for i, (_, name) in enumerate(g12.spl.firmware):
        (tmp_path / name).write_bytes(bytes([i + 1]) * 0x100)
    spl, fit = b"\x11" * 0x8000, b"\x22" * (stage.CHUNK + 4)
    boot.spl_boot(fake.device(), g12, spl, fit, 0x08000000, tmp_path, [(0x09000000, b"\x33" * 8)])

    window = g12.bl2_addr
    staged = [("large", window, rom.BLOCK), ("run", window), ("identify",)]
    assert transfers(fake) == (
        staged * 3  # the DDR firmware files
        + [("write", window), ("run", window), ("identify",)]
        + staged * 2  # the FIT, in two chunks
        + staged  # the --load
        + [("write", window), ("run", window)]
    )
    for i, (addr, _) in enumerate(g12.spl.firmware):
        assert fake.peek(addr, 0x100) == bytes([i + 1]) * 0x100
    assert fake.peek(0x08000000, len(fit)) == fit
    assert fake.peek(0x09000000, 8) == b"\x33" * 8
    assert fake.peek(window, len(spl)) == spl


def test_spl_boot_g12_needs_the_firmware():
    with pytest.raises(usb.Error, match="firmware"):
        boot.spl_boot(FakeUsb().device(), PROFILES["g12"], b"", b"")
    with pytest.raises(usb.Error, match="no SPL flow"):
        boot.spl_boot(FakeUsb().device(), PROFILES["axg"], b"", b"")
