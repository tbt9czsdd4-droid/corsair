"""Register-only GHDL + cocotb regression tests (no Quartus altera_mf required)."""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from cocotb_tools.runner import get_runner

from corsair import BitField, Register, RegisterMap, config, generators
from scripts.compile_altera_libs import find_ghdl

HDL_DIR = Path(__file__).resolve().parent


@pytest.fixture(autouse=True)
def _reset_globcfg():
    config.set_globcfg(config.default_globcfg())
    yield
    config.set_globcfg(config.default_globcfg())


def _make_regonly_rmap() -> RegisterMap:
    rmap = RegisterMap()

    r_ctrl = Register("CTRL", "Control register", 0x0000)
    r_ctrl.add_bitfields(
        [
            BitField("ENABLE", "Enable", reset=0, width=1, lsb=0, access="rw", hardware="o"),
            BitField("MODE", "Mode", reset=1, width=2, lsb=4, access="rw", hardware="o"),
            BitField("DATA", "Data", reset=0x123456, width=24, lsb=8, access="rw", hardware="o"),
        ]
    )

    r_status = Register("STATUS", "Status register", 0x0004)
    r_status.add_bitfields(
        [
            BitField("READY", "Ready input", reset=1, width=1, lsb=0, access="ro", hardware="i"),
            BitField("ERR", "Error flag", reset=0, width=1, lsb=1, access="roc", hardware="s"),
        ]
    )

    r_fifo = Register("FIFO", "Queue register", 0x0008)
    r_fifo.add_bitfields(
        BitField("DATA", "Queue word", reset=0, width=16, lsb=0, access="rw", hardware="q")
    )

    rmap.add_registers([r_ctrl, r_status, r_fifo])
    return rmap


@pytest.mark.hdl
@pytest.mark.parametrize("reset_mode", ["sync_pos", "sync_neg", "async_pos", "async_neg"])
def test_ghdl_regonly_amm(tmp_path: Path, reset_mode: str) -> None:
    """Simulate register-only AMM VHDL in GHDL without Quartus libraries."""
    find_ghdl()  # Fail clearly if GHDL is not installed

    cfg = config.default_globcfg()
    cfg["register_reset"] = reset_mode
    config.set_globcfg(cfg)

    rmap = _make_regonly_rmap()
    entity = f"regonly_{reset_mode}"
    out_vhd = tmp_path / f"{entity}.vhd"
    generators.Vhdl(rmap, str(out_vhd), interface="amm", read_filler=0xA5A55A5A).generate()

    vhd_text = out_vhd.read_text()
    assert "altera_mf" not in vhd_text
    assert "DEVICE_FAMILY" not in vhd_text

    build_dir = tmp_path / "sim_build"
    ghdl_flags = ["--std=08"]
    waves = os.environ.get("CORSAIR_WAVES", "0") == "1"

    runner = get_runner("ghdl")
    runner.build(
        sources=[out_vhd],
        hdl_toplevel=entity,
        build_args=ghdl_flags,
        build_dir=build_dir,
        always=True,
    )

    existing_pythonpath = os.environ.get("PYTHONPATH", "")
    pythonpath = (
        f"{HDL_DIR}{os.pathsep}{existing_pythonpath}"
        if existing_pythonpath
        else str(HDL_DIR)
    )

    results_xml = build_dir / "results.xml"
    runner.test(
        hdl_toplevel=entity,
        test_module="cocotb_regonly_tb",
        test_args=ghdl_flags,
        build_dir=build_dir,
        test_dir=build_dir,
        results_xml=str(results_xml),
        waves=waves,
        extra_env={
            "PYTHONPATH": pythonpath,
            "CORSAIR_RESET_MODE": reset_mode,
        },
    )
    tree = ET.parse(results_xml)
    testcases = tree.findall(".//testcase")
    assert len(testcases) == 4, (
        f"Expected 4 cocotb regonly testcases, got {len(testcases)}"
    )
