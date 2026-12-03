"""Standalone Cyclone V Quartus Prime Lite synthesis/fitting/STA verification."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.quartus.quartus_runner import (
    find_inferred_latches,
    get_sta_worst_slack,
    parse_int_metric,
    parse_kv_panel,
    parse_quartus_message_counts,
    parse_table_panel,
    run_quartus_flow,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
STANDALONE_RAM_VHD = REPO_ROOT / "tests" / "hdl_ghdl" / "standalone_tdp_ram.vhd"
STANDALONE_RAM_TOP_VHD = Path(__file__).resolve().parent / "standalone_ram_top.vhd"

SDC_100MHZ = """\
create_clock -name clk -period 10.000 [get_ports {clk}]
derive_clock_uncertainty
"""


@pytest.mark.quartus
def test_standalone_altsyncram_cyclone_v_synth(tmp_path: Path) -> None:
    """Verify Cyclone V M10K TDP single-clock inference for depths 1024, 300, and 1."""
    result = run_quartus_flow(
        work_dir=tmp_path / "quartus_standalone_ram",
        project_name="standalone_ram_top",
        top_entity="standalone_ram_top",
        vhdl_files=[STANDALONE_RAM_VHD, STANDALONE_RAM_TOP_VHD],
        sdc_content=SDC_100MHZ,
        family="Cyclone V",
        preferred_part="5CSEMA5F31C6",
    )

    # 1. Analysis & Synthesis: 0 errors, 0 warnings, 0 inferred latches
    map_errors, map_warnings = parse_quartus_message_counts(result.steps["map"].stdout)
    assert map_errors == 0, f"quartus_map errors={map_errors}\n{result.steps['map'].stdout}"
    assert map_warnings == 0, f"quartus_map warnings={map_warnings}\n{result.steps['map'].stdout}"
    assert find_inferred_latches(result.map_rpt) == []

    # 2. Fitter Summary: 0 fabric registers, exact 42,400 block memory bits
    fitter_summary_rows = result.reports.get("Fitter||Fitter Summary")
    assert fitter_summary_rows, f"Missing Fitter Summary panel; keys={list(result.reports)}"
    fitter_summary = parse_kv_panel(fitter_summary_rows)

    total_regs = parse_int_metric(fitter_summary["Total registers"])
    total_mem_bits = parse_int_metric(fitter_summary["Total block memory bits"])
    total_ram_blocks = parse_int_metric(fitter_summary["Total RAM Blocks"])
    assert total_regs == 0, f"Expected 0 fabric registers, got {total_regs}"
    assert total_mem_bits == 42400, f"Expected 42400 block memory bits, got {total_mem_bits}"
    assert total_ram_blocks >= 8, f"Expected >= 8 RAM blocks, got {total_ram_blocks}"

    # 3. Fitter RAM Summary: verify all 3 instances use M10K True Dual Port Single Clock
    ram_summary_rows = result.reports.get("Fitter||Resource Section||Fitter RAM Summary")
    assert ram_summary_rows, f"Missing Fitter RAM Summary panel; keys={list(result.reports)}"
    ram_records = parse_table_panel(ram_summary_rows)
    assert len(ram_records) == 3, f"Expected 3 RAM instances, got {ram_records}"

    expected_instances = {
        "u_ram1": {"depth": 1024, "min_m10k": 4},
        "u_ram2": {"depth": 300, "min_m10k": 2},
        "u_ram3": {"depth": 1, "min_m10k": 1},
    }

    matched: dict[str, dict[str, str]] = {}
    for rec in ram_records:
        name = rec.get("Name", "")
        for inst_key in expected_instances:
            if (
                f":{inst_key}|" in name
                or f"|{inst_key}|" in name
                or name.endswith(f":{inst_key}")
            ):
                matched[inst_key] = rec

    assert set(matched.keys()) == set(expected_instances.keys()), (
        f"Could not match all expected RAM instances in Fitter RAM Summary: {ram_records}"
    )

    for inst_key, spec in expected_instances.items():
        rec = matched[inst_key]
        assert rec.get("Mode") == "True Dual Port", f"{inst_key}: {rec}"
        assert rec.get("Clock Mode") == "Single Clock", f"{inst_key}: {rec}"
        assert parse_int_metric(rec["Port A Depth"]) == spec["depth"], f"{inst_key}: {rec}"
        assert parse_int_metric(rec["Port A Width"]) == 32, f"{inst_key}: {rec}"
        assert parse_int_metric(rec["Port B Depth"]) == spec["depth"], f"{inst_key}: {rec}"
        assert parse_int_metric(rec["Port B Width"]) == 32, f"{inst_key}: {rec}"
        assert rec.get("Port A Input Registers") == "yes", f"{inst_key}: {rec}"
        assert rec.get("Port A Output Registers") == "no", f"{inst_key}: {rec}"
        assert rec.get("Port B Input Registers") == "yes", f"{inst_key}: {rec}"
        assert rec.get("Port B Output Registers") == "no", f"{inst_key}: {rec}"
        assert parse_int_metric(rec["M10K blocks"]) >= spec["min_m10k"], f"{inst_key}: {rec}"
        assert parse_int_metric(rec["MLABs"]) == 0, f"{inst_key}: {rec}"
        assert rec.get("Mixed Width RDW Mode") == "Don't care", f"{inst_key}: {rec}"
        assert rec.get("Port A RDW Mode") == "New data", f"{inst_key}: {rec}"
        assert rec.get("Port B RDW Mode") == "New data", f"{inst_key}: {rec}"

    # 4. Timing Analyzer: 0 errors, 0 warnings, positive minimum pulse width slack
    sta_errors, sta_warnings = parse_quartus_message_counts(result.steps["sta"].stdout)
    assert sta_errors == 0, f"quartus_sta errors={sta_errors}\n{result.steps['sta'].stdout}"
    assert sta_warnings == 0, f"quartus_sta warnings={sta_warnings}\n{result.steps['sta'].stdout}"

    mpw_slack = get_sta_worst_slack(result.reports, "Minimum Pulse Width Summary")
    assert mpw_slack is not None, f"Missing Minimum Pulse Width Summary; keys={list(result.reports)}"
    assert mpw_slack >= 0.0, f"Negative minimum pulse width slack: {mpw_slack} ns"
