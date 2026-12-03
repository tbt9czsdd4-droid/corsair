"""Pytest harness for standalone Altera altsyncram simulation with GHDL + cocotb."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from cocotb_tools.runner import get_runner

from scripts.compile_altera_libs import ensure_altera_mf

HDL_DIR = Path(__file__).resolve().parent
STANDALONE_RAM_VHD = HDL_DIR / "standalone_tdp_ram.vhd"


@pytest.mark.hdl
@pytest.mark.altera
@pytest.mark.parametrize(
    ("depth", "addr_w"),
    [
        pytest.param(1024, 10, id="depth_1024"),
        pytest.param(300, 9, id="depth_300_non_pow2"),
        pytest.param(1, 1, id="depth_1_min"),
    ],
)
def test_standalone_altsyncram(tmp_path: Path, depth: int, addr_w: int) -> None:
    """Compile and simulate standalone_tdp_ram against real Quartus altera_mf."""
    altera_mf = ensure_altera_mf(std="08")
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
        sources=[STANDALONE_RAM_VHD],
        hdl_toplevel="standalone_tdp_ram",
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

    runner.test(
        hdl_toplevel="standalone_tdp_ram",
        test_module="cocotb_standalone_ram",
        parameters={"ADDR_W": addr_w, "DEPTH": depth},
        test_args=ghdl_flags,
        build_dir=build_dir,
        test_dir=build_dir,
        results_xml=str(build_dir / "results.xml"),
        waves=waves,
        extra_env={
            "PYTHONPATH": pythonpath,
            "RAM_DEPTH": str(depth),
        },
    )
