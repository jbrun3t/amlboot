# SPDX-License-Identifier: Apache-2.0 OR MIT
import pytest
from click.testing import CliRunner

from amlboot import cli, rom, usb
from fake import FakeUsb


@pytest.fixture
def fake(monkeypatch):
    fake = FakeUsb()
    monkeypatch.setattr(usb.Device, "open", classmethod(lambda cls, path, timeout: fake.device(timeout)))
    return fake


def run(*args):
    return CliRunner().invoke(cli.main, args)


def test_identify(fake):
    result = run("identify")
    assert result.exit_code == 0
    assert result.output.splitlines()[0] == "ROM 2.2, stage 0.0"


def test_read_hexdump_and_file(fake, tmp_path):
    fake.poke(0xD9000000, b"AML!" + bytes(range(20)))
    result = run("read", "0xd9000000", "18")
    assert result.exit_code == 0
    assert result.output.splitlines() == [
        "d9000000: 41 4d 4c 21 00 01 02 03 04 05 06 07 08 09 0a 0b  AML!............",
        "d9000010: 0c 0d" + " " * 42 + "  ..",
    ]
    out = tmp_path / "dump.bin"
    assert run("read", "0xd9000000", "4", "-o", str(out)).exit_code == 0
    assert out.read_bytes() == b"AML!"


def test_write_and_run(fake, tmp_path):
    f = tmp_path / "blob"
    f.write_bytes(b"\x11" * 70)
    assert run("write", "--large", "0xd9004000", str(f)).exit_code == 0
    assert fake.peek(0xD9004000, 70) == b"\x11" * 70
    assert run("run", "0xd9004000", "--no-keep-power").exit_code == 0
    assert fake.ran == [0xD9004000]


def test_write_block(fake, tmp_path):
    f = tmp_path / "blob"
    f.write_bytes(b"\x22" * 70)
    assert run("write", "--large", "0xfffc0000", str(f), "--block", "64").exit_code == 0
    assert fake.peek(0xFFFC0000, 128) == b"\x22" * 70 + bytes(58)
    assert [r[3] for r in fake.requests(rom.REQ_WR_LARGE_MEM)] == [1, 1]


def test_write_uses_write_mem(fake, tmp_path):
    f = tmp_path / "blob"
    f.write_bytes(b"\x33" * 100)
    assert run("write", "0xfffa0000", str(f)).exit_code == 0
    assert fake.peek(0xFFFA0000, 100) == b"\x33" * 100
    assert not fake.requests(rom.REQ_WR_LARGE_MEM)


def test_read_large(fake, tmp_path):
    fake.poke(0x01000000, b"\x44" * 100)
    out = tmp_path / "out"
    assert run("read", "--large", "--block", "64", "0x01000000", "100", "-o", str(out)).exit_code == 0
    assert out.read_bytes() == b"\x44" * 100
    assert not fake.requests(rom.REQ_READ_MEM)


def test_run_wait(fake):
    assert run("run", "0xfffa0000", "--wait").exit_code == 0
    assert fake.ran == [0xFFFA0000]
    assert fake.log[-1][:2] == ("ctrl in", rom.REQ_IDENTIFY)


def test_write_is_staged_outside_the_g12_window(fake, tmp_path):
    fake.rom = (3, 2)
    f = tmp_path / "blob"
    f.write_bytes(b"\x55" * 100)
    assert run("write", "--large", "0xfffc0000", str(f)).exit_code == 0
    assert fake.peek(0xFFFC0000, 100) == b"\x55" * 100
    assert fake.ran == [0xFFFA0000]
    assert run("write", "0xfffa8000", str(f)).exit_code == 0
    assert fake.ran == [0xFFFA0000]


def test_bad_number(fake):
    result = run("read", "zz", "4")
    assert result.exit_code == 2
    assert "is not a number" in result.output


def test_errors_are_reported(monkeypatch):
    def missing(cls, path, timeout):
        raise usb.NotFound("no 1b8e device")

    monkeypatch.setattr(usb.Device, "open", classmethod(missing))
    result = run("identify")
    assert result.exit_code == 1
    assert "no 1b8e device" in result.output


def test_spl(fake, tmp_path):
    spl, fit, script = tmp_path / "spl", tmp_path / "fit", tmp_path / "script"
    spl.write_bytes(b"\x11" * 0x100)
    fit.write_bytes(b"\x22" * 0x100)
    script.write_bytes(b"\x33" * 8)
    result = run("spl", str(spl), str(fit), "--fit-addr", "0x08000000", "--load", f"0x09000000:{script}")
    assert result.exit_code == 0, result.output
    assert fake.ran == [0xD9000000, 0xD9000000]
    assert fake.peek(0x08000000, 0x100) == b"\x22" * 0x100
    assert fake.peek(0x09000000, 8) == b"\x33" * 8


def test_acs_errors_are_reported(tmp_path):
    f = tmp_path / "acs.bin"
    f.write_bytes(bytes(0x1000))
    result = run("acs", "dump", str(f))
    assert result.exit_code == 1
    assert "no ACS header" in result.output
