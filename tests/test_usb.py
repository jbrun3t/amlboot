# SPDX-License-Identifier: Apache-2.0 OR MIT
import errno
import struct

import pytest
import usb.core

from amlboot import bl2, rom
from amlboot import usb as aml
from fake import FakeUsb


@pytest.mark.parametrize(
    "data, expected",
    [
        (b"", 0),
        (struct.pack("<II", 1, 2), 3),
        (struct.pack("<I", 1) + b"\x05", 6),
        (struct.pack("<I", 1) + b"\x05\x06", 1 + 0x0605),
        (struct.pack("<I", 1) + b"\x05\x06\x07", 1 + 0x070605),
        (struct.pack("<II", 0xFFFFFFFF, 2), 1),
    ],
)
def test_checksum(data, expected):
    assert bl2.checksum(data) == expected


def test_identify():
    fake = FakeUsb()
    i = fake.device().identify()
    assert i == aml.Identity((2, 2), (0, 0), False, True)


def test_write_read_mem_split_in_64_bytes():
    fake = FakeUsb()
    dev = fake.device()
    data = bytes(range(100))
    dev.write_mem(0xD9001000, data)
    assert [(e[2], e[3], len(e[4])) for e in fake.requests(rom.REQ_WRITE_MEM)] == [
        (0xD900, 0x1000, 64),
        (0xD900, 0x1040, 36),
    ]
    assert dev.read_mem(0xD9001000, 100) == data
    assert [(e[3], e[4]) for e in fake.requests(rom.REQ_READ_MEM)] == [(0x1000, 64), (0x1040, 36)]


def test_write_large_writes_the_rest_as_a_smaller_block():
    fake = FakeUsb()
    fake.device().write_large(0x0200C000, b"\xaa" * 100, block=64)
    ctrls = fake.requests(rom.REQ_WR_LARGE_MEM)
    assert [c[2:] for c in ctrls] == [
        (64, 1, struct.pack("<IIII", 0x0200C000, 64, 0, 0)),
        (36, 1, struct.pack("<IIII", 0x0200C040, 36, 0, 0)),
    ]
    bulk = [e[1] for e in fake.log if e[0] == "bulk out"]
    assert bulk == [b"\xaa" * 64, b"\xaa" * 36]


def test_write_large_completes_the_last_word_from_memory():
    fake = FakeUsb()
    fake.poke(0x0200C000, b"\x55" * 8)
    fake.device().write_large(0x0200C000, b"\xaa" * 6, block=64)
    (ctrl,) = fake.requests(rom.REQ_WR_LARGE_MEM)
    assert ctrl[2:] == (8, 1, struct.pack("<IIII", 0x0200C000, 8, 0, 0))
    assert fake.peek(0x0200C000, 8) == b"\xaa" * 6 + b"\x55" * 2


def test_write_mem_completes_the_last_word_from_memory():
    fake = FakeUsb()
    fake.poke(0xFFFC0000, b"\x55" * 72)
    fake.device().write_mem(0xFFFC0000, b"\xaa" * 70)
    assert [len(r[4]) for r in fake.requests(rom.REQ_WRITE_MEM)] == [64, 8]
    assert fake.peek(0xFFFC0000, 72) == b"\xaa" * 70 + b"\x55" * 2


def test_write_large_splits_over_65535_blocks():
    fake = FakeUsb()
    fake.device().write_large(0x1000, bytes(rom.LARGE_MAX_BLOCKS + 2), block=1)
    ctrls = fake.requests(rom.REQ_WR_LARGE_MEM)
    assert [(c[3], struct.unpack("<II", c[4][:8])) for c in ctrls] == [
        (rom.LARGE_MAX_BLOCKS, (0x1000, rom.LARGE_MAX_BLOCKS)),
        (2, (0x1000 + rom.LARGE_MAX_BLOCKS, 2)),
    ]


def test_read_large():
    fake = FakeUsb()
    fake.bulk_in = [b"\x01" * 64, b"\x02" * 64]
    assert fake.device().read_large(0x1000, 100, block=64) == b"\x01" * 64 + b"\x02" * 36
    (ctrl,) = fake.requests(rom.REQ_RD_LARGE_MEM)
    assert ctrl[2:] == (64, 2, struct.pack("<IIII", 0x1000, 128, 0, 0))


def test_fill_mem_packs_eight_pairs_per_transfer():
    fake = FakeUsb()
    pairs = [(0x1000 + 4 * i, i) for i in range(9)]
    fake.device().fill_mem(pairs)
    sizes = [len(e[4]) for e in fake.requests(rom.REQ_FILL_MEM)]
    assert sizes == [64, 8]
    assert fake.requests(rom.REQ_FILL_MEM)[1][4] == struct.pack("<II", 0x1020, 8)


def test_modify_mem_encoding():
    fake = FakeUsb()
    fake.device().modify_mem(4, 0xC1104000, 0x10, 0x30, 0)
    (e,) = fake.requests(rom.REQ_MODIFY_MEM)
    assert e[2:] == (4, 0, struct.pack("<IIII", 0xC1104000, 0x10, 0x30, 0))


@pytest.mark.parametrize("keep_power, arg", [(True, 0xD9000010), (False, 0xD9000000)])
def test_run_encoding(keep_power, arg):
    fake = FakeUsb()
    fake.device().run(0xD9000000, keep_power)
    (e,) = fake.requests(rom.REQ_RUN_IN_ADDR)
    assert e[2:] == (0xD900, 0x0000, struct.pack("<I", arg))


def test_aux_and_password_encoding():
    fake = FakeUsb()
    dev = fake.device()
    dev.write_aux(0xD9000010, 7)
    assert dev.read_aux(0xD9000010) == 0
    dev.password(b"secret")
    assert fake.requests(rom.REQ_WRITE_AUX)[0][2:] == (0xD900, 0x0010, struct.pack("<I", 7))
    assert fake.requests(rom.REQ_READ_AUX)[0][2:] == (0xD900, 0x0010, 4)
    assert fake.requests(rom.REQ_PASSWORD)[0][2:] == (0, 0, b"secret")


def amlc(seq=3, size=0x1000, offset=0x10000, flags=0, end=0):
    return b"AMLC" + struct.pack("<IIIBB", seq, size, offset, flags, end).ljust(508, b"\0")


def test_amlc_request_parse():
    assert bl2.AmlcRequest.from_bytes(amlc(flags=1, end=1)) == bl2.AmlcRequest(3, 0x1000, 0x10000, True, True)
    with pytest.raises(aml.ProtocolError):
        bl2.AmlcRequest.from_bytes(b"XXXX" + bytes(508))


def test_get_and_write_amlc():
    fake = FakeUsb()
    dev = fake.device()
    fake.bulk_in = [amlc(seq=5, size=0x20000 + 600, offset=0x10000)]
    req = bl2.get_amlc(dev)
    data = bytes(range(256)) * ((0x20000 + 600) // 256) + bytes(range((0x20000 + 600) % 256))
    fake.bulk_in = [b"OKAY" + bytes(12)] * 4
    bl2.write_amlc(dev, req, data)
    writes = fake.requests(bl2.REQ_WRITE_AMLC)
    assert [(w[2], w[3]) for w in writes] == [
        (0, 0xFFFF),
        (0x10000 // 512, 0xFFFF),
        (0x20000 // 512, 599),
        (0x10000 // 512, 511),
    ]
    amls = [e[1] for e in fake.log if e[0] == "bulk out"][-1]
    assert amls[:16] == struct.pack("<4sB3xII", b"AMLS", 5, bl2.checksum(data), 0)
    assert amls[16:] == data[16:512]


def test_amlc_nack_raises():
    fake = FakeUsb()
    fake.bulk_in = [b"FAIL" + bytes(12)]
    with pytest.raises(aml.ProtocolError):
        bl2.write_amlc(fake.device(), bl2.AmlcRequest(0, 4, 0, False, True), b"abcd")


@pytest.mark.parametrize(
    "error, expected",
    [
        (usb.core.USBTimeoutError("timeout", -7, errno.ETIMEDOUT), aml.Timeout),
        (usb.core.USBError("denied", -3, errno.EACCES), aml.PermissionDenied),
        (usb.core.USBError("pipe", -9, errno.EPIPE), aml.ProtocolError),
    ],
)
def test_usb_errors_are_typed(error, expected):
    fake = FakeUsb()

    def fail(*args):
        raise error

    fake.ctrl_transfer = fail
    with pytest.raises(expected):
        fake.device().identify()
