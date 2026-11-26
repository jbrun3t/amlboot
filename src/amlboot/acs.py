# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Amlogic board configuration (ACS) decoding, and the U-Boot SPL board data made from it.

The ACS (`acs.bin`) is the board data Amlogic's BL2 carries after its code. A G12 ACS is linked
at 0xfffaf000: its header pointer, at offset 4, and its table addresses are absolute.

The SPL takes the values as devicetree nodes (U-Boot
doc/device-tree-bindings/memory-controllers/amlogic,meson-spl.txt); `g12_dts()` writes them for
one board.
"""

import struct
from dataclasses import dataclass

G12_BASE = 0xFFFAF000
DDR_SET_MAGIC = 0x2E676663  # "cfg."
LPDDR4 = 2

# ddr_set_t (vendor arch-g12b/timing.h): name, struct format, count
_DDR_SET = [
    ("magic", "I", 1), ("fast_boot", "B", 4), ("board_id", "B", 1), ("version", "B", 1),
    ("dram_type", "B", 1), ("disabled_dbyte", "B", 1), ("is_2t_timing", "B", 1),
    ("hdt_ctrl", "B", 1), ("rank_config", "B", 1), ("diagnose", "B", 1),
    ("imem_load_addr", "I", 1), ("dmem_load_addr", "I", 1), ("imem_load_size", "H", 1),
    ("dmem_load_size", "H", 1), ("base_addr", "I", 1), ("start_offset", "I", 1),
    ("cs0_size_mb", "H", 1), ("cs1_size_mb", "H", 1), ("training_sequence_ctrl", "H", 2),
    ("phy_odt_config_rank", "B", 2), ("reserved0", "B", 2), ("dfi_odt_config", "I", 1),
    ("freq_mhz", "H", 4), ("pll_bypass_en", "B", 1), ("rdbi_wr_enable", "B", 1),
    ("rfc_type", "B", 1), ("lpddr4x", "B", 1), ("pll_ssc_mode", "I", 1),
    ("clk_drv_ohm", "H", 1), ("cs_drv_ohm", "H", 1), ("ac_drv_ohm", "H", 1),
    ("soc_data_drv_ohm_p", "H", 1), ("soc_data_drv_ohm_n", "H", 1),
    ("soc_data_odt_ohm_p", "H", 1), ("soc_data_odt_ohm_n", "H", 1),
    ("dram_data_drv_ohm", "H", 1), ("dram_data_odt_ohm", "H", 1), ("dram_ac_odt_ohm", "H", 1),
    ("soc_clk_slew_rate", "H", 1), ("soc_cs_slew_rate", "H", 1), ("soc_ac_slew_rate", "H", 1),
    ("soc_data_slew_rate", "H", 1), ("vref_output_permil", "H", 1),
    ("vref_receiver_permil", "H", 1), ("vref_dram_permil", "H", 1),
    ("max_core_freq_mhz", "H", 1), ("ac_trace_delay", "B", 10), ("lpddr4_vout_div3", "B", 1),
    ("lpddr4_x8_mode", "B", 1), ("ac_pinmux", "B", 28), ("dfi_pinmux", "B", 26),
    ("slt_test_function", "B", 2), ("tdqs2dq", "H", 1), ("dram_data_wr_odt_ohm", "B", 1),
    ("bit_time_control_2d", "B", 1), ("dmc_remap", "I", 5), ("lpddr34_ca_remap", "B", 4),
    ("lpddr34_dq_remap", "B", 32), ("dram_rtt_nom_wr_park", "I", 2), ("ddr_func", "I", 1),
    ("trained", "B", 0x17C),
]
_DDR_SET_FMT = "<" + "".join(f"{n}{f}" for _, f, n in _DDR_SET)
DDR_SET_SIZE = struct.calcsize(_DDR_SET_FMT)

# Macro names of <dt-bindings/memory/meson-dram.h>
_RANK_CONFIG = {
    1: "MESON_G12_16BIT_CH0", 2: "MESON_G12_32BIT_RANK0_CH0", 3: "MESON_G12_32BIT_RANK01_CH01",
    4: "MESON_G12_16BIT_RANK01_CH0", 5: "MESON_G12_32BIT_16BIT_RANK0_CH0",
    6: "MESON_G12_32BIT_16BIT_RANK01_CH0", 7: "MESON_G12_32BIT_RANK01_CH0",
    8: "MESON_G12_32BIT_RANK0_CH01",
}
_RFC_TYPE = {
    9: "MESON_G12_RFC_LPDDR4_2GBX1", 10: "MESON_G12_RFC_LPDDR4_3GBX1",
    11: "MESON_G12_RFC_LPDDR4_4GBX1", 12: "MESON_G12_RFC_LPDDR4_6GBX1",
    13: "MESON_G12_RFC_LPDDR4_8GBX1",
}

# bl2_reg_t flags: Amlogic's BL2 runs the table in passes, each in table order
_REG_WRITE, _REG_WRITE_EARLY, _REG_HW_ID, _REG_MATCH, _REG_VARIANT, _REG_WRITE_LATE = (
    0x01, 0x81, 0x82, 0x83, 0xC0, 0x02)


class AcsError(Exception):
    pass


@dataclass
class Write:
    reg: int
    mask: int
    value: int
    delay_us: int


def tables(acs: bytes, base: int = G12_BASE) -> dict[str, tuple[int, int]]:
    """The ACS tables, as name: (file offset, size)."""
    hdr = struct.unpack_from("<I", acs, 4)[0] - base
    if not 0 <= hdr <= len(acs) - 16 * 7 or acs[hdr:hdr + 5] != b"acs__":
        raise AcsError("no ACS header")
    out = {}
    for i in range(6):
        magic, _ver, size, addr = struct.unpack_from("<5sBHQ", acs, hdr + 16 * (i + 1))
        name = magic.rstrip(b"\0").decode(errors="replace")
        if name and size and 0 <= addr - base <= len(acs) - size:
            out[name] = (addr - base, size)
    return out


def g12_ddr_set(acs: bytes, dram_type: int = LPDDR4, entry: int | None = None) -> dict:
    """A `ddrs_` entry of a DRAM type, as field: value (lists for arrays): the first of that
    type, or the table's entry `entry`, counted from 1 as Amlogic's BL2 prints it ("Cfg max: 4,
    cur: 1"). The BL2 tries the entries in turn until one trains; the SPL takes one."""
    off, size = tables(acs).get("ddrs_", (0, 0))
    count = size // DDR_SET_SIZE
    if entry is not None and not 1 <= entry <= count:
        raise AcsError(f"ddrs_ entry {entry} out of 1..{count}")
    for i in range(count) if entry is None else [entry - 1]:
        vals = struct.unpack_from(_DDR_SET_FMT, acs, off + i * DDR_SET_SIZE)
        d, k = {}, 0
        for name, _, n in _DDR_SET:
            d[name] = vals[k] if n == 1 else list(vals[k:k + n])
            k += n
        if d["magic"] == DDR_SET_MAGIC and d["dram_type"] == dram_type:
            return d
    if entry is not None:
        raise AcsError(f"ddrs_ entry {entry} is not of DRAM type {dram_type}")
    raise AcsError(f"no ddrs_ entry of DRAM type {dram_type}")


def g12_pll_set(acs: bytes) -> tuple[int, list[int]]:
    """The `pll__` entry: pxp and ddr_pll_cntl[7]."""
    off, size = tables(acs).get("pll__", (0, 0))
    if size < 0x5C:
        raise AcsError("no pll__ entry")
    return struct.unpack_from("<H", acs, off + 2)[0], list(struct.unpack_from("<7I", acs, off + 0x40))


def g12_writes(acs: bytes, hw_id: int) -> list[Write]:
    """The board's `bl2r_` writes, in the order Amlogic's BL2 does them on a board whose
    hardware ID reads `hw_id`."""
    off, size = tables(acs).get("bl2r_", (0, 0))
    regs = [struct.unpack_from("<IIIHB", acs, off + 16 * i) for i in range(size // 16)]

    def flagged(flag):
        return [Write(r, m, v, d) for r, v, m, d, f in regs if f == flag]

    variant = None
    for r, v, _m, _d, f in regs:
        if f == _REG_MATCH and r == hw_id:
            variant = v
            break
    out = flagged(_REG_WRITE) + flagged(_REG_WRITE_EARLY)
    if variant is not None:
        out += flagged(_REG_VARIANT | variant)
    return out + flagged(_REG_WRITE_LATE)


def _cells(values, fmt="0x{:x}"):
    return " ".join(fmt.format(v) for v in values)


def _bytes(name, values):
    return f"\t\t{name} = /bits/ 8 <" + " ".join(str(v) for v in values) + ">;"


def g12_dts(acs: bytes, hw_id: int = 0, entry: int | None = None) -> str:
    """U-Boot SPL board data, as a devicetree fragment, from a G12 ACS."""
    c = g12_ddr_set(acs, entry=entry)
    pxp, pll = g12_pll_set(acs)
    if pxp or any(pll):
        raise AcsError("the pll__ entry sets the DDR PLL, which the SPL does not take")
    if c["rank_config"] not in _RANK_CONFIG or c["rfc_type"] not in _RFC_TYPE:
        raise AcsError(f"rank_config {c['rank_config']} or rfc_type {c['rfc_type']} unknown")

    writes = g12_writes(acs, hw_id)
    lines = [
        "// SPDX-License-Identifier: GPL-2.0+ OR MIT",
        "/* Generated by `amlboot acs dump` from the board's Amlogic ACS (acs.bin)"
        + ("" if entry is None else f", ddrs_ entry {entry}") + " */",
        "",
        "#include <dt-bindings/memory/meson-dram.h>",
        "",
        "/ {",
        "\tboard-setup {",
        '\t\tcompatible = "amlogic,meson-spl-board";',
        "\t\tbootph-pre-ram;",
    ]
    if writes:
        rows = [f"<0x{w.reg:08x} 0x{w.mask:08x} 0x{w.value:08x} {w.delay_us}>" for w in writes]
        lines.append("\t\tamlogic,writes = " + ",\n\t\t\t\t ".join(rows) + ";")
    lines += [
        "\t};",
        "",
        "\tdram {",
        '\t\tcompatible = "amlogic,meson-g12-lpddr4";',
        "\t\tbootph-pre-ram;",
        f"\t\tclock-frequency = <{c['freq_mhz'][0] * 1000000}>;",
        f"\t\tamlogic,rank-config = <{_RANK_CONFIG[c['rank_config']]}>;",
        f"\t\tamlogic,rfc-type = <{_RFC_TYPE[c['rfc_type']]}>;",
        f"\t\tamlogic,disabled-dbytes = <0x{c['disabled_dbyte']:x}>;",
        f"\t\tamlogic,sequence-ctrl = <{_cells(c['training_sequence_ctrl'])}>;",
        f"\t\tamlogic,hdt-ctrl = <0x{c['hdt_ctrl']:x}>;",
        f"\t\tamlogic,phy-odt-config-rank = <{_cells(c['phy_odt_config_rank'])}>;",
        f"\t\tamlogic,dfi-odt-config = <0x{c['dfi_odt_config']:x}>;",
        f"\t\tamlogic,dmc-addrmap = <{_cells(c['dmc_remap'], '0x{:08x}')}>;",
        _bytes("amlogic,dq-remap", c["lpddr34_dq_remap"]),
        f"\t\tamlogic,soc-clk-drive-ohms = <{c['clk_drv_ohm']}>;",
        f"\t\tamlogic,soc-cs-drive-ohms = <{c['cs_drv_ohm']}>;",
        f"\t\tamlogic,soc-ac-drive-ohms = <{c['ac_drv_ohm']}>;",
        f"\t\tamlogic,soc-dq-drive-ohms = <{c['soc_data_drv_ohm_p']} {c['soc_data_drv_ohm_n']}>;",
        f"\t\tamlogic,soc-dq-odt-ohms = <{c['soc_data_odt_ohm_p']} {c['soc_data_odt_ohm_n']}>;",
        f"\t\tamlogic,dram-dq-drive-ohms = <{c['dram_data_drv_ohm']}>;",
        f"\t\tamlogic,dram-dq-odt-ohms = <{c['dram_data_odt_ohm']}>;",
        f"\t\tamlogic,dram-ca-odt-ohms = <{c['dram_ac_odt_ohm']}>;",
        "\t\tamlogic,soc-slew-rate = <" + _cells([c["soc_clk_slew_rate"], c["soc_cs_slew_rate"],
                                                  c["soc_ac_slew_rate"], c["soc_data_slew_rate"]])
        + ">;",
    ]
    flags = [
        ("amlogic,lpddr4x", c["lpddr4x"]),
        ("amlogic,cmd-2t", c["is_2t_timing"]),
        ("amlogic,pll-bypass", c["pll_bypass_en"] & 1),
        ("amlogic,read-dbi", c["rdbi_wr_enable"] & 1),
        ("amlogic,write-dbi", c["rdbi_wr_enable"] & 2),
        ("amlogic,x8-mode", c["lpddr4_x8_mode"]),
        ("amlogic,vddq-div3", c["lpddr4_vout_div3"]),
    ]
    lines += [f"\t\t{name};" for name, on in flags if on]
    optional = [
        ("amlogic,vref-output-permille", c["vref_output_permil"]),
        ("amlogic,vref-receiver-permille", c["vref_receiver_permil"]),
        ("amlogic,vref-dram-permille", c["vref_dram_permil"]),
        ("amlogic,max-core-freq-mhz", c["max_core_freq_mhz"]),
    ]
    lines += [f"\t\t{name} = <{v}>;" for name, v in optional if v]
    if any(c["ac_trace_delay"]):
        lines.append(_bytes("amlogic,ac-trace-delay", c["ac_trace_delay"]))
    if any(c["ac_pinmux"][:3]):
        lines.append(_bytes("amlogic,ca-pinmux", c["ac_pinmux"][:20]))
    if any(c["lpddr34_ca_remap"]):
        lines.append(_bytes("amlogic,ca-remap", c["lpddr34_ca_remap"]))
    if c["pll_ssc_mode"]:
        lines.append(f"\t\tamlogic,pll-ssc = <0x{c['pll_ssc_mode']:08x}>;")
    lines += ["\t};", "};", ""]
    return "\n".join(lines)
