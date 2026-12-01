# SPDX-License-Identifier: Apache-2.0 OR MIT
import hashlib
import struct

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
