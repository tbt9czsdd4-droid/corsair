"""Deterministic GHDL + cocotb verification of Corsair-generated CSR+RAM Avalon-MM VHDL."""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from cocotb_tools.runner import get_runner

from corsair import BitField, Ram, Register, RegisterMap, config, generators
from scripts.compile_altera_libs import ensure_altera_mf

HDL_DIR = Path(__file__).resolve().parent


@pytest.fixture(autouse=True)
def _reset_globcfg():
    config.set_globcfg(config.default_globcfg())
    yield
    config.set_globcfg(config.default_globcfg())


def _make_mixed_interleaved_rmap() -> RegisterMap:
    rmap = RegisterMap()

    r_ctrl = Register("CTRL", "Control register", 0x0000)
    r_ctrl.add_bitfields(
        [
            BitField("ENABLE", "Enable", reset=0, width=1, lsb=0, access="rw", hardware="o"),
            BitField("MODE", "Mode", reset=1, width=2, lsb=4, access="rw", hardware="o"),
            BitField("DATA", "Data", reset=0x123456, width=24, lsb=8, access="rw", hardware="o"),
        ]
    )

    r_fifo = Register("FIFO", "Queue register", 0x0004)
    r_fifo.add_bitfields(
        BitField("DATA", "Queue word", reset=0, width=16, lsb=0, access="rw", hardware="q")
    )

    r_status = Register("STATUS", "Status register", 0x2000)
    r_status.add_bitfields(
        [
            BitField("READY", "Ready input", reset=1, width=1, lsb=0, access="ro", hardware="i"),
            BitField("ERR", "Clear-on-read error", reset=0, width=1, lsb=1, access="roc", hardware="s"),
        ]
    )

    rmap.add_registers([r_ctrl, r_fifo, r_status])
    rmap.add_rams(
        [
            Ram("SAMPLE_RAM", "Shared sample memory", 0x1000, 1024),
            Ram("CONFIG_RAM", "Shared configuration memory", 0x3000, 256),
        ]
    )
    return rmap


def _make_adjacent_unaligned_rmap() -> RegisterMap:
    rmap = RegisterMap()

    r_ctrl = Register("CTRL", "Leading control register", 0x0000)
    r_ctrl.add_bitfields(
        BitField("EN", "Enable", reset=0, width=1, lsb=0, access="rw", hardware="o")
    )

    r_status = Register("STATUS", "Trailing status register", 0x04B8)
    r_status.add_bitfields(
        BitField("OK", "OK input", reset=1, width=1, lsb=0, access="ro", hardware="i")
    )

    rmap.add_registers([r_ctrl, r_status])
    rmap.add_rams(
        [
            Ram("ODD_RAM", "300-word unaligned-base RAM", 0x0004, 300),
            Ram("TINY_RAM", "1-word adjacent RAM", 0x04B4, 1),
        ]
    )
    return rmap


def _make_ram_only_rmap() -> RegisterMap:
    rmap = RegisterMap()
    rmap.add_rams(
        [
            Ram("TINY_RAM", "Single-word scratchpad", 0x0000, 1),
            Ram("ODD_RAM", "Non-power-of-two buffer", 0x0004, 300),
        ]
    )
    return rmap


def _assert_cocotb_results(results_xml: Path, expected_tests: int) -> None:
    """Verify cocotb actually executed and passed the expected number of testcases."""
    assert results_xml.is_file(), f"Missing cocotb results XML: {results_xml}"
    tree = ET.parse(results_xml)
    testcases = tree.findall(".//testcase")
    assert len(testcases) == expected_tests, (
        f"Expected {expected_tests} cocotb testcases in {results_xml}, "
        f"got {len(testcases)}: {[tc.get('name') for tc in testcases]}"
    )
    for tc in testcases:
        failure = tc.find("failure")
        error = tc.find("error")
        assert failure is None and error is None, (
            f"cocotb testcase {tc.get('name')} failed: {ET.tostring(tc, encoding='unicode')}"
        )


def _run_cocotb_vhdl(
    tmp_path: Path,
    rmap: RegisterMap,
    entity: str,
    *,
    read_filler: int,
    test_filter: str,
    expected_tests: int,
    reset_mode: str = "sync_pos",
    address_width: int = 16,
) -> None:
    """Generate VHDL from Corsair, compile against real altera_mf, and run cocotb."""
    altera_mf = ensure_altera_mf(std="08")

    cfg = config.default_globcfg()
    cfg["register_reset"] = reset_mode
    cfg["address_width"] = address_width
    config.set_globcfg(cfg)

    out_vhd = tmp_path / f"{entity}.vhd"
    generators.Vhdl(rmap, str(out_vhd), interface="amm", read_filler=read_filler).generate()

    ghdl_flags = [
        "--std=08",
        "--ieee=synopsys",
        "-fexplicit",
        "-frelaxed",
        "-Wno-hide",
        f"-P{altera_mf.lib_dir}",
    ]

    build_dir = tmp_path / "sim_build"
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
        test_module="cocotb_ram_tb",
        test_filter=test_filter,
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
    _assert_cocotb_results(results_xml, expected_tests=expected_tests)


@pytest.mark.hdl
@pytest.mark.altera
def test_ghdl_mixed_interleaved_deterministic(tmp_path: Path) -> None:
    """Run all deterministic CSR+RAM functional tests on mixed_interleaved topology."""
    _run_cocotb_vhdl(
        tmp_path,
        _make_mixed_interleaved_rmap(),
        "dut_mixed_interleaved",
        read_filler=0xBAD0CAFE,
        test_filter=r"\.test_mixed_",
        expected_tests=7,
        reset_mode="sync_pos",
    )


@pytest.mark.hdl
@pytest.mark.altera
def test_ghdl_adjacent_unaligned_deterministic(tmp_path: Path) -> None:
    """Run boundary, non-power-of-two OOB, and depth=1 tests on adjacent_and_unaligned_base."""
    _run_cocotb_vhdl(
        tmp_path,
        _make_adjacent_unaligned_rmap(),
        "dut_adjacent_unaligned",
        read_filler=0xDEADBEEF,
        test_filter=r"\.test_adj_",
        expected_tests=2,
        reset_mode="sync_pos",
    )


@pytest.mark.hdl
@pytest.mark.altera
def test_ghdl_ram_only_deterministic(tmp_path: Path) -> None:
    """Run deterministic tests on RAM-only topology (zero CSRs)."""
    _run_cocotb_vhdl(
        tmp_path,
        _make_ram_only_rmap(),
        "dut_ram_only",
        read_filler=0xFEED1234,
        test_filter=r"\.test_ram_only_sw_fabric_and_oob$",
        expected_tests=1,
        reset_mode="sync_pos",
    )


@pytest.mark.hdl
@pytest.mark.altera
def test_ghdl_ram_only_addr_w2_deterministic(tmp_path: Path) -> None:
    """Run deterministic tests on minimum address_width=2 single-word RAM-only topology."""
    cfg = config.default_globcfg()
    cfg["address_width"] = 2
    config.set_globcfg(cfg)

    rmap = RegisterMap()
    rmap.add_rams(Ram("ONE_WORD", "Single word at addr_w=2", 0x0, 1))

    _run_cocotb_vhdl(
        tmp_path,
        rmap,
        "dut_ram_only_w2",
        read_filler=0xFEED1234,
        test_filter=r"\.test_ram_only_addr_w2_ops$",
        expected_tests=1,
        reset_mode="sync_pos",
        address_width=2,
    )


@pytest.mark.hdl
@pytest.mark.altera
@pytest.mark.parametrize("reset_mode", ["sync_pos", "sync_neg", "async_pos", "async_neg"])
def test_ghdl_ram_reset_modes(tmp_path: Path, reset_mode: str) -> None:
    """Verify idle reset, mid-read reset, write-during-reset blocking, and RAM preservation across all 4 reset modes."""
    _run_cocotb_vhdl(
        tmp_path,
        _make_mixed_interleaved_rmap(),
        f"dut_mixed_rst_{reset_mode}",
        read_filler=0xBAD0CAFE,
        test_filter=r"\.test_rst_",
        expected_tests=3,
        reset_mode=reset_mode,
    )
