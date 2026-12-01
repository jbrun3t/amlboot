# SPDX-License-Identifier: Apache-2.0 OR MIT
"""A fake device: records every transfer and models what the flows depend on.

Memory is sparse; READ/WRITE/WR_LARGE/RD_LARGE act on it. IDENTIFY reports stage 0.0 until a RUN of
the BL2 address, then 0.8. A RUN of a GX parameter block processes it like BL2 does, and a RUN of a
G12 staging image like its copier does.
"""

import struct

from amlboot import bl2, rom, stage, usb
from amlboot.soc import PROFILES


class FakeEndpoint:
    def __init__(self, fake, direction):
        self.fake = fake
        self.direction = direction

    def write(self, data, timeout):
        self.fake.log.append(("bulk out", bytes(data)))
        self.fake.on_bulk_out(bytes(data))
        return len(data)

    def read(self, length, timeout):
        data = self.fake.bulk_in.pop(0)
        self.fake.log.append(("bulk in", data))
        return data


class FakeUsb:
    def __init__(self, bl2_addr=0xD9000000, dram_mb=0x800):
        self.log = []
        self.mem = {}
        self.rom = (2, 2)
        self.stage = (0, 0)
        self.bl2_addr = bl2_addr
        self.dram_mb = dram_mb
        self.bulk_in = []
        self._large = None
        self.ran = []

    def device(self, timeout=5.0):
        return usb.Device(self, FakeEndpoint(self, "out"), FakeEndpoint(self, "in"), timeout)

    def poke(self, addr, data):
        for i, b in enumerate(data):
            self.mem[addr + i] = b

    def peek(self, addr, length):
        return bytes(self.mem.get(addr + i, 0) for i in range(length))

    def ctrl_transfer(self, rtype, req, value, index, data_or_length, timeout):
        addr = value << 16 | index
        if rtype == 0xC0:
            self.log.append(("ctrl in", req, value, index, data_or_length))
            if req == rom.REQ_IDENTIFY:
                return bytes([*self.rom, *self.stage, 0, 1, 0, 0])
            if req == rom.REQ_READ_MEM:
                return self.peek(addr, data_or_length)
            if req == rom.REQ_READ_AUX:
                return bytes(4)
            raise AssertionError(f"unexpected IN request {req:#x}")
        data = bytes(data_or_length or b"")
        self.log.append(("ctrl out", req, value, index, data))
        if req == rom.REQ_WRITE_MEM:
            self.poke(addr, data)
        elif req == rom.REQ_WR_LARGE_MEM:
            dest, size, _, _ = struct.unpack("<IIII", data)
            self._large = [dest, size, value]
        elif req == rom.REQ_RD_LARGE_MEM:
            src, size, _, _ = struct.unpack("<IIII", data)
            self.bulk_in += [self.peek(src + off, value) for off in range(0, size, value)]
        elif req == rom.REQ_RUN_IN_ADDR:
            self.ran.append(addr)
            self.on_run(addr)
        return len(data)

    def on_bulk_out(self, data):
        if self._large:
            dest, size, block = self._large
            assert len(data) == block
            self.poke(dest, data)
            self._large = [dest + block, size - block, block] if size > block else None

    def on_run(self, addr):
        if addr == PROFILES["g12"].bl2_addr and self.peek(0xFFFA1000, len(stage.COPIER)) == stage.COPIER:
            params = 0xFFFA1000 + stage.PARAMS
            dest, size, _, _ = struct.unpack("<IIII", self.peek(params, 16))
            self.poke(dest, self.peek(0xFFFA1000 + stage.DATA, size))
            self.poke(params + 8, struct.pack("<II", 0, stage.DONE))
            return
        if addr == self.bl2_addr:
            self.stage = (0, 8)
            return
        words = list(struct.unpack("<8I", self.peek(addr, 32)))
        if words[0] != bl2.PARAM_MAGIC:
            return
        words[0] = bl2.RESULT_MAGIC
        if words[2] == bl2.RUN_DDR_INIT:
            words[3], words[6] = 0, self.dram_mb
        elif words[2] == bl2.RUN_FIP:
            words[3] = 0
            self.stage = None
        self.poke(addr, struct.pack("<8I", *words))

    def requests(self, req):
        return [e for e in self.log if e[0].startswith("ctrl") and e[1] == req]
