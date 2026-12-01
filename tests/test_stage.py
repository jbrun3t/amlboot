# SPDX-License-Identifier: Apache-2.0 OR MIT
import hashlib
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from amlboot import image, rom, stage, usb
from amlboot.soc import PROFILES
from fake import FakeUsb

G12 = PROFILES["g12"]


def test_g12_image_layout_and_digest():
    img = image.g12_image(b"\x01\x02\x03")
    assert len(img) == image.G12_IMAGE_SIZE
    hdr = img[0x10:0x50]
    magic, total, size, _, major, minor = struct.unpack_from("<4sIBBBB", hdr)
    assert (magic, total, size, major, minor) == (b"@AML", 0xFFF0, 0x40, 1, 1)
    assert img[0x1000:0x1003] == b"\x01\x02\x03"
    assert img[0x50:0x70] == hashlib.sha256(hdr + img[0x70:]).digest()


def test_g12_image_rejects_a_large_payload():
    with pytest.raises(usb.Error):
        image.g12_image(bytes(image.G12_PAYLOAD_SIZE + 1))


def test_write_staged_copies_chunk_by_chunk():
    fake = FakeUsb()
    data = bytes(range(256)) * ((stage.CHUNK * 2 + 100) // 256 + 1)
    data = data[: stage.CHUNK * 2 + 100]
    stage.write_staged(fake.device(), G12, 0xFFFC0000, data)
    assert fake.peek(0xFFFC0000, len(data)) == data
    assert fake.peek(0xFFFC0000 + len(data), 4) == bytes(4)
    assert fake.ran == [G12.bl2_addr] * 3
    assert {r[2] for r in fake.requests(rom.REQ_WR_LARGE_MEM)} == {4096}


def test_write_staged_refuses_the_window():
    with pytest.raises(usb.ProtocolError):
        stage.write_staged(FakeUsb().device(), G12, 0xFFFAF000, bytes(0x2000))


def test_write_staged_reports_a_bad_copy(monkeypatch):
    fake = FakeUsb()
    run = fake.on_run

    def corrupt(addr):
        run(addr)
        fake.poke(0xFFFA1000 + stage.PARAMS + 8, struct.pack("<I", 3))

    monkeypatch.setattr(fake, "on_run", corrupt)
    with pytest.raises(usb.ProtocolError, match="3 bytes differ"):
        stage.write_staged(fake.device(), G12, 0x01000000, b"abcd")


def test_write_detects_the_family_only_for_a_write_it_may_stage():
    fake = FakeUsb()
    fake.rom = (3, 2)
    stage.write(fake.device(), G12.window[0], b"\x11" * 8)
    assert not fake.requests(rom.REQ_IDENTIFY) and not fake.ran
    stage.write(fake.device(), 0x01000000, b"\x22" * 8)
    assert len(fake.requests(rom.REQ_IDENTIFY)) == 2  # detection, then the wait of the copier run
    assert fake.ran == [G12.bl2_addr]
    assert fake.peek(0x01000000, 8) == b"\x22" * 8


def test_write_is_direct_outside_a_window():
    fake = FakeUsb()
    stage.write(fake.device(), 0x01000000, b"\x33" * 8, block=64)
    assert [r[1] for r in fake.log if r[0] == "ctrl in"] == [rom.REQ_IDENTIFY]
    assert len(fake.requests(rom.REQ_WR_LARGE_MEM)) == 1 and not fake.ran
    stage.write(fake.device(), 0x01000000, b"\x44" * 8, PROFILES["gx"])
    assert len(fake.requests(rom.REQ_IDENTIFY)) == 1
    assert len(fake.requests(rom.REQ_WRITE_MEM)) == 1


def test_write_staged_ignores_the_block():
    fake = FakeUsb()
    stage.write(fake.device(), 0x01000000, b"\x55" * 8, G12, block=64)
    assert len(fake.requests(rom.REQ_IDENTIFY)) == 1  # the wait of the copier run, no detection
    assert {r[2] for r in fake.requests(rom.REQ_WR_LARGE_MEM)} == {rom.BLOCK}
    assert fake.peek(0x01000000, 8) == b"\x55" * 8


@pytest.mark.skipif(
    not (shutil.which("aarch64-linux-gnu-gcc") and shutil.which("aarch64-linux-gnu-objcopy")),
    reason="no aarch64-linux-gnu toolchain",
)
def test_copier_is_g12_stage_s(tmp_path):
    # the build commands of the g12_stage.S header
    source = Path(stage.__file__).with_name("g12_stage.S")
    elf, binary = tmp_path / "g12_stage.elf", tmp_path / "g12_stage.bin"
    subprocess.run(["aarch64-linux-gnu-gcc", "-nostdlib", "-static", "-Wl,-Ttext=0xfffa1000",
                    "-o", elf, source], check=True)
    subprocess.run(["aarch64-linux-gnu-objcopy", "-O", "binary", "-j", ".text", elf, binary], check=True)
    assert binary.read_bytes()[: stage.PARAMS] == stage.COPIER.ljust(stage.PARAMS, b"\0")
