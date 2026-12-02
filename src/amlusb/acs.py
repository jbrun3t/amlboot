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

from amlusb.transport import Error

G12_BASE	= 0xFFFAF000
DDR_SET_MAGIC	= 0x2E676663  # "cfg."
LPDDR4		= 2

# ddr_set_t (vendor arch-g12b/timing.h): name, struct format, count
_DDR_SET = [
    ("magic", "I", 1),
    ("fast_boot", "B", 4),
    ("board_id", "B", 1),
    ("version", "B", 1),
    ("dram_type", "B", 1),
    ("disabled_dbyte", "B", 1),
    ("is_2t_timing", "B", 1),
    ("hdt_ctrl", "B", 1),
    ("rank_config", "B", 1),
    ("diagnose", "B", 1),
    ("imem_load_addr", "I", 1),
    ("dmem_load_addr", "I", 1),
    ("imem_load_size", "H", 1),
    ("dmem_load_size", "H", 1),
    ("base_addr", "I", 1),
    ("start_offset", "I", 1),
    ("cs0_size_mb", "H", 1),
    ("cs1_size_mb", "H", 1),
    ("training_sequence_ctrl", "H", 2),
    ("phy_odt_config_rank", "B", 2),
    ("reserved0", "B", 2),
    ("dfi_odt_config", "I", 1),
    ("freq_mhz", "H", 4),
    ("pll_bypass_en", "B", 1),
    ("rdbi_wr_enable", "B", 1),
    ("rfc_type", "B", 1),
    ("lpddr4x", "B", 1),
    ("pll_ssc_mode", "I", 1),
    ("clk_drv_ohm", "H", 1),
    ("cs_drv_ohm", "H", 1),
    ("ac_drv_ohm", "H", 1),
    ("soc_data_drv_ohm_p", "H", 1),
    ("soc_data_drv_ohm_n", "H", 1),
    ("soc_data_odt_ohm_p", "H", 1),
    ("soc_data_odt_ohm_n", "H", 1),
    ("dram_data_drv_ohm", "H", 1),
    ("dram_data_odt_ohm", "H", 1),
    ("dram_ac_odt_ohm", "H", 1),
    ("soc_clk_slew_rate", "H", 1),
    ("soc_cs_slew_rate", "H", 1),
    ("soc_ac_slew_rate", "H", 1),
    ("soc_data_slew_rate", "H", 1),
    ("vref_output_permil", "H", 1),
    ("vref_receiver_permil", "H", 1),
    ("vref_dram_permil", "H", 1),
    ("max_core_freq_mhz", "H", 1),
    ("ac_trace_delay", "B", 10),
    ("lpddr4_vout_div3", "B", 1),
    ("lpddr4_x8_mode", "B", 1),
    ("ac_pinmux", "B", 28),
    ("dfi_pinmux", "B", 26),
    ("slt_test_function", "B", 2),
    ("tdqs2dq", "H", 1),
    ("dram_data_wr_odt_ohm", "B", 1),
    ("bit_time_control_2d", "B", 1),
    ("dmc_remap", "I", 5),
    ("lpddr34_ca_remap", "B", 4),
    ("lpddr34_dq_remap", "B", 32),
    ("dram_rtt_nom_wr_park", "I", 2),
    ("ddr_func", "I", 1),
    ("trained", "B", 0x17C),
]
_DDR_SET_FMT	= "<" + "".join(f"{n}{f}" for _, f, n in _DDR_SET)
DDR_SET_SIZE	= struct.calcsize(_DDR_SET_FMT)

# amlogic,rank-config and amlogic,rfc-type values: the macro names of U-Boot's
# include/dt-bindings/memory/meson-dram.h, which the generated devicetree includes
_RANK_CONFIG = {
    1: "MESON_G12_16BIT_CH0",
    2: "MESON_G12_32BIT_RANK0_CH0",
    3: "MESON_G12_32BIT_RANK01_CH01",
    4: "MESON_G12_16BIT_RANK01_CH0",
    5: "MESON_G12_32BIT_16BIT_RANK0_CH0",
    6: "MESON_G12_32BIT_16BIT_RANK01_CH0",
    7: "MESON_G12_32BIT_RANK01_CH0",
    8: "MESON_G12_32BIT_RANK0_CH01",
}
_RFC_TYPE = {
    9:  "MESON_G12_RFC_LPDDR4_2GBX1",
    10: "MESON_G12_RFC_LPDDR4_3GBX1",
    11: "MESON_G12_RFC_LPDDR4_4GBX1",
    12: "MESON_G12_RFC_LPDDR4_6GBX1",
    13: "MESON_G12_RFC_LPDDR4_8GBX1",
}

# Cell formats of the dram node properties; _BYTES is /bits/ 8 cells, _FLAG a property without value
_HEX, _HEX32, _DEC, _BYTES, _FLAG = "0x{:x}", "0x{:08x}", "{}", "bytes", "flag"

# The dram node, in order: property, the field or fields of _dram_fields() it takes, cell format,
# whether it is left out when all its values are 0
_DRAM = [
    ("clock-frequency", "freq_hz", _DEC, False),
    ("amlogic,rank-config", "rank_config", _DEC, False),
    ("amlogic,rfc-type", "rfc_type", _DEC, False),
    ("amlogic,disabled-dbytes", "disabled_dbyte", _HEX, False),
    ("amlogic,sequence-ctrl", "training_sequence_ctrl", _HEX, False),
    ("amlogic,hdt-ctrl", "hdt_ctrl", _HEX, False),
    ("amlogic,phy-odt-config-rank", "phy_odt_config_rank", _HEX, False),
    ("amlogic,dfi-odt-config", "dfi_odt_config", _HEX, False),
    ("amlogic,dmc-addrmap", "dmc_remap", _HEX32, False),
    ("amlogic,dq-remap", "lpddr34_dq_remap", _BYTES, False),
    ("amlogic,soc-clk-drive-ohms", "clk_drv_ohm", _DEC, False),
    ("amlogic,soc-cs-drive-ohms", "cs_drv_ohm", _DEC, False),
    ("amlogic,soc-ac-drive-ohms", "ac_drv_ohm", _DEC, False),
    ("amlogic,soc-dq-drive-ohms", ("soc_data_drv_ohm_p", "soc_data_drv_ohm_n"), _DEC, False),
    ("amlogic,soc-dq-odt-ohms", ("soc_data_odt_ohm_p", "soc_data_odt_ohm_n"), _DEC, False),
    ("amlogic,dram-dq-drive-ohms", "dram_data_drv_ohm", _DEC, False),
    ("amlogic,dram-dq-odt-ohms", "dram_data_odt_ohm", _DEC, False),
    ("amlogic,dram-ca-odt-ohms", "dram_ac_odt_ohm", _DEC, False),
    ("amlogic,soc-slew-rate",
     ("soc_clk_slew_rate", "soc_cs_slew_rate", "soc_ac_slew_rate", "soc_data_slew_rate"), _HEX, False),
    ("amlogic,lpddr4x", "lpddr4x", _FLAG, True),
    ("amlogic,cmd-2t", "is_2t_timing", _FLAG, True),
    ("amlogic,pll-bypass", "pll_bypass", _FLAG, True),
    ("amlogic,read-dbi", "read_dbi", _FLAG, True),
    ("amlogic,write-dbi", "write_dbi", _FLAG, True),
    ("amlogic,x8-mode", "lpddr4_x8_mode", _FLAG, True),
    ("amlogic,vddq-div3", "lpddr4_vout_div3", _FLAG, True),
    ("amlogic,vref-output-permille", "vref_output_permil", _DEC, True),
    ("amlogic,vref-receiver-permille", "vref_receiver_permil", _DEC, True),
    ("amlogic,vref-dram-permille", "vref_dram_permil", _DEC, True),
    ("amlogic,max-core-freq-mhz", "max_core_freq_mhz", _DEC, True),
    ("amlogic,ac-trace-delay", "ac_trace_delay", _BYTES, True),
    ("amlogic,ca-pinmux", "ca_pinmux", _BYTES, True),
    ("amlogic,ca-remap", "lpddr34_ca_remap", _BYTES, True),
    ("amlogic,pll-ssc", "pll_ssc_mode", _HEX32, True),
]

# bl2_reg_t flags, the BL2 init stage of an entry (Amlogic's BL2_INIT_STAGE_*): the BL2 runs the
# table once per stage, each in table order
_STAGE_1		= 0x01	# written in the first pass
_STAGE_PWM_PRE_INIT	= 0x81	# written in the second pass
_STAGE_PWM_CHK_HW	= 0x82	# how the BL2 reads the hardware ID: not a write (see g12_writes' hw_id)
_STAGE_PWM_CFG_GROUP	= 0x83	# not a write: reg is a hardware ID, value the variant it selects
_STAGE_PWM_INIT		= 0xC0	# | variant: written in the third pass, on that variant only
_STAGE_2		= 0x02	# written in the last pass


class AcsError(Error):
    pass


@dataclass
class Write:
    reg: int
    mask: int
    value: int
    delay_us: int


def tables(acs: bytes) -> dict[str, tuple[int, int]]:
    """The ACS tables, as name: (file offset, size)."""
    if len(acs) < 8:
        raise AcsError("no ACS header")
    hdr = struct.unpack_from("<I", acs, 4)[0] - G12_BASE
    if not 0 <= hdr <= len(acs) - 16 * 7 or acs[hdr:hdr + 5] != b"acs__":
        raise AcsError("no ACS header")
    out = {}
    for i in range(6):
        magic, _ver, size, addr = struct.unpack_from("<5sBHQ", acs, hdr + 16 * (i + 1))
        name = magic.rstrip(b"\0").decode(errors="replace")
        if name and size and 0 <= addr - G12_BASE <= len(acs) - size:
            out[name] = (addr - G12_BASE, size)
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
    if size < 0x5C:  # pll_set_t up to the end of ddr_pll_cntl
        raise AcsError("no pll__ entry")
    # pll_set_t: pxp at 2, ddr_pll_cntl[7] at 0x40
    return struct.unpack_from("<H", acs, off + 2)[0], list(struct.unpack_from("<7I", acs, off + 0x40))


def g12_writes(acs: bytes, hw_id: int) -> list[Write]:
    """The board's `bl2r_` writes, in the order Amlogic's BL2 does them on a board whose
    hardware ID reads `hw_id`."""
    off, size = tables(acs).get("bl2r_", (0, 0))
    regs = [struct.unpack_from("<IIIHB", acs, off + 16 * i) for i in range(size // 16)]

    def flagged(flag):
        return [Write(r, m, v, d) for r, v, m, d, f in regs if f == flag]

    variant = next((v for r, v, _m, _d, f in regs if f == _STAGE_PWM_CFG_GROUP and r == hw_id), None)
    out = flagged(_STAGE_1) + flagged(_STAGE_PWM_PRE_INIT)
    if variant is not None:
        out += flagged(_STAGE_PWM_INIT | variant)
    return out + flagged(_STAGE_2)


def _dram_fields(c: dict) -> dict:
    """The ddr_set_t fields `c`, and the values derived from them that the dram node takes."""
    return c | {
        "freq_hz": c["freq_mhz"][0] * 1000000,
        "rank_config": _RANK_CONFIG[c["rank_config"]],
        "rfc_type": _RFC_TYPE[c["rfc_type"]],
        "pll_bypass": c["pll_bypass_en"] & 1,
        "read_dbi": c["rdbi_wr_enable"] & 1,
        "write_dbi": c["rdbi_wr_enable"] & 2,
        # the SPL takes 20 entries, and only when one of the first three is set (U-Boot
        # arch/arm/mach-meson/dram-g12a.c)
        "ca_pinmux": c["ac_pinmux"][:20] if any(c["ac_pinmux"][:3]) else [],
    }


def _property(name: str, values: list, fmt: str) -> str:
    if fmt == _FLAG:
        return f"\t\t{name};"
    if fmt == _BYTES:
        return f"\t\t{name} = /bits/ 8 <" + " ".join(str(v) for v in values) + ">;"
    return f"\t\t{name} = <" + " ".join(fmt.format(v) for v in values) + ">;"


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
        "/* Generated from the board's Amlogic ACS (acs.bin)"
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
    ]
    fields = _dram_fields(c)
    for name, keys, fmt, optional in _DRAM:
        values = []
        for key in (keys,) if isinstance(keys, str) else keys:
            v = fields[key]
            values += v if isinstance(v, list) else [v]
        if not optional or any(values):
            lines.append(_property(name, values, fmt))
    lines += ["\t};", "};", ""]
    return "\n".join(lines)
