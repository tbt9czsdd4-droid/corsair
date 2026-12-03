"""Cyclone V Quartus Prime Lite synthesis/fitting/STA verification for Corsair CSR+RAM VHDL."""

from __future__ import annotations

from pathlib import Path

import pytest

from corsair import RegisterMap, config, generators
from tests.quartus.quartus_runner import (
    find_inferred_latches,
    get_sta_worst_slack,
    parse_int_metric,
    parse_kv_panel,
    parse_quartus_message_counts,
    parse_table_panel,
    run_quartus_flow,
)

MIXED_CSR_RAM_YAML = """\
regmap:
  - name: CTRL
    description: Control register
    address: 0x0000
    bitfields:
      - name: ENABLE
        description: Enable processing
        reset: 0
        width: 1
        lsb: 0
        access: rw
        hardware: o
      - name: MODE
        description: Operating mode
        reset: 1
        width: 2
        lsb: 4
        access: rw
        hardware: o
      - name: GAIN
        description: Gain setting
        reset: 0x10
        width: 8
        lsb: 8
        access: rw
        hardware: o

  - name: SAMPLE_RAM
    type: ram
    description: Shared 1024-word sample memory
    address: 0x1000
    depth: 1024

  - name: STATUS
    description: Status register
    address: 0x2000
    bitfields:
      - name: READY
        description: Processing ready
        reset: 0
        width: 1
        lsb: 0
        access: ro
        hardware: i
      - name: ERR
        description: Clear-on-read error flag
        reset: 0
        width: 1
        lsb: 1
        access: roc
        hardware: s

  - name: CONFIG_RAM
    type: ram
    description: Shared 300-word configuration memory
    address: 0x3000
    depth: 300
"""

SDC_100MHZ = """\
create_clock -name clk -period 10.000 [get_ports {clk}]
derive_clock_uncertainty
"""


@pytest.fixture(autouse=True)
def _reset_globcfg():
    config.set_globcfg(config.default_globcfg())
    yield
    config.set_globcfg(config.default_globcfg())


def _match_ram_instances(
    records: list[dict[str, str]],
    expected_keys: set[str],
) -> dict[str, dict[str, str]]:
    """Match Quartus RAM Summary rows by VHDL hierarchy instance label."""
    matched: dict[str, dict[str, str]] = {}
    for rec in records:
        name = rec.get("Name", "")
        for inst_key in expected_keys:
            if (
                f":{inst_key}|" in name
                or f"|{inst_key}|" in name
                or name.endswith(f":{inst_key}")
            ):
                matched[inst_key] = rec
    return matched


@pytest.mark.quartus
def test_corsair_mixed_csr_ram_cyclone_v_synth(tmp_path: Path) -> None:
    """Generate mixed CSR+RAM VHDL from YAML and verify Cyclone V M10K synthesis, fit, and STA."""
    yaml_path = tmp_path / "corsair_mixed_ram.yaml"
    vhdl_path = tmp_path / "corsair_mixed_ram.vhd"
    yaml_path.write_text(MIXED_CSR_RAM_YAML, encoding="utf-8")

    cfg = config.default_globcfg()
    cfg["address_width"] = 16
    cfg["data_width"] = 32
    cfg["register_reset"] = "sync_pos"
    config.set_globcfg(cfg)

    rmap = RegisterMap()
    rmap.read_file(str(yaml_path))
    assert rmap.has_rams
    assert [ram.name for ram in rmap.rams] == ["SAMPLE_RAM", "CONFIG_RAM"]
    assert [reg.name for reg in rmap.regs] == ["CTRL", "STATUS"]

    generators.Vhdl(
        rmap,
        path=str(vhdl_path),
        read_filler=0xDEADBEEF,
        interface="amm",
        device_family="Cyclone V",
    ).generate()
    assert vhdl_path.is_file()

    result = run_quartus_flow(
        work_dir=tmp_path / "quartus_corsair_mixed_ram",
        project_name="corsair_mixed_ram",
        top_entity="corsair_mixed_ram",
        vhdl_files=[vhdl_path],
        sdc_content=SDC_100MHZ,
        family="Cyclone V",
        preferred_part="5CSEMA5F31C6",
    )

    # 1. Analysis & Synthesis: 0 errors, 0 inferred latches, RAM Summary present
    map_errors, _ = parse_quartus_message_counts(result.steps["map"].stdout)
    assert map_errors == 0, f"quartus_map errors={map_errors}\n{result.steps['map'].stdout}"
    assert find_inferred_latches(result.map_rpt) == [], (
        f"Inferred latches found in map report: {find_inferred_latches(result.map_rpt)}"
    )

    synth_ram_rows = result.reports.get("Analysis & Synthesis||Analysis & Synthesis RAM Summary")
    assert synth_ram_rows, (
        f"Missing Analysis & Synthesis RAM Summary panel; keys={list(result.reports)}"
    )
    synth_ram_records = parse_table_panel(synth_ram_rows)
    assert len(synth_ram_records) == 2, (
        f"Expected 2 RAM instances in Analysis & Synthesis RAM Summary, got {synth_ram_records}"
    )

    expected_instances = {
        "u_ram_sample_ram": {"depth": 1024, "size_bits": 32768, "min_m10k": 4},
        "u_ram_config_ram": {"depth": 300, "size_bits": 9600, "min_m10k": 2},
    }
    synth_matched = _match_ram_instances(synth_ram_records, set(expected_instances.keys()))
    assert set(synth_matched.keys()) == set(expected_instances.keys()), (
        f"Could not match expected RAMs in Analysis & Synthesis RAM Summary: {synth_ram_records}"
    )
    for inst_key, spec in expected_instances.items():
        srec = synth_matched[inst_key]
        assert srec.get("Mode") == "True Dual Port", f"{inst_key}: {srec}"
        assert parse_int_metric(srec["Port A Depth"]) == spec["depth"], f"{inst_key}: {srec}"
        assert parse_int_metric(srec["Port A Width"]) == 32, f"{inst_key}: {srec}"
        assert parse_int_metric(srec["Port B Depth"]) == spec["depth"], f"{inst_key}: {srec}"
        assert parse_int_metric(srec["Port B Width"]) == 32, f"{inst_key}: {srec}"
        assert parse_int_metric(srec["Size"]) == spec["size_bits"], f"{inst_key}: {srec}"

    # 2. Fitter Summary: 0 errors, block memory bits >= 42368, M10K blocks >= 6, registers < 1500
    fit_errors, _ = parse_quartus_message_counts(result.steps["fit"].stdout)
    assert fit_errors == 0, f"quartus_fit errors={fit_errors}\n{result.steps['fit'].stdout}"

    fitter_summary_rows = result.reports.get("Fitter||Fitter Summary")
    assert fitter_summary_rows, f"Missing Fitter Summary panel; keys={list(result.reports)}"
    fitter_summary = parse_kv_panel(fitter_summary_rows)

    total_regs = parse_int_metric(fitter_summary["Total registers"])
    total_mem_bits = parse_int_metric(fitter_summary["Total block memory bits"])
    total_ram_blocks = parse_int_metric(fitter_summary["Total RAM Blocks"])
    assert 0 < total_regs < 1500, f"Unexpected Total registers: {total_regs}"
    assert total_mem_bits >= 42368, (
        f"Expected Total block memory bits >= 42368, got {total_mem_bits}"
    )
    assert total_ram_blocks >= 6, (
        f"Expected Total RAM Blocks >= 6, got {total_ram_blocks}"
    )

    # 3. Fitter RAM Summary: verify both Corsair RAMs use M10K True Dual Port Single Clock
    ram_summary_rows = result.reports.get("Fitter||Resource Section||Fitter RAM Summary")
    assert ram_summary_rows, f"Missing Fitter RAM Summary panel; keys={list(result.reports)}"
    ram_records = parse_table_panel(ram_summary_rows)
    assert len(ram_records) == 2, f"Expected 2 RAM instances, got {ram_records}"

    matched = _match_ram_instances(ram_records, set(expected_instances.keys()))
    assert set(matched.keys()) == set(expected_instances.keys()), (
        f"Could not match all expected RAM instances in Fitter RAM Summary: {ram_records}"
    )

    total_m10k = 0
    for inst_key, spec in expected_instances.items():
        rec = matched[inst_key]
        m10k = parse_int_metric(rec["M10K blocks"])
        mlabs = parse_int_metric(rec["MLABs"])
        total_m10k += m10k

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
        assert m10k >= spec["min_m10k"], f"{inst_key}: {rec}"
        assert mlabs == 0, f"{inst_key}: {rec}"
        assert rec.get("Mixed Width RDW Mode") == "Don't care", f"{inst_key}: {rec}"
        assert rec.get("Port A RDW Mode") == "New data", f"{inst_key}: {rec}"
        assert rec.get("Port B RDW Mode") == "New data", f"{inst_key}: {rec}"

    assert total_m10k >= 6, f"Expected total M10K blocks >= 6, got {total_m10k}"

    # 4. Timing Analyzer: 0 errors, 0 warnings, non-negative internal setup/hold/MPW slack at 100 MHz
    sta_errors, sta_warnings = parse_quartus_message_counts(result.steps["sta"].stdout)
    assert sta_errors == 0, f"quartus_sta errors={sta_errors}\n{result.steps['sta'].stdout}"
    assert sta_warnings == 0, f"quartus_sta warnings={sta_warnings}\n{result.steps['sta'].stdout}"

    setup_slack = get_sta_worst_slack(result.reports, "Setup Summary")
    assert setup_slack is not None, (
        f"Missing Timing Analyzer Setup Summary; keys={list(result.reports)}"
    )
    assert setup_slack >= 0.0, f"Negative internal setup slack at 100 MHz: {setup_slack} ns"

    hold_slack = get_sta_worst_slack(result.reports, "Hold Summary")
    assert hold_slack is not None, (
        f"Missing Timing Analyzer Hold Summary; keys={list(result.reports)}"
    )
    assert hold_slack >= 0.0, f"Negative internal hold slack at 100 MHz: {hold_slack} ns"

    mpw_slack = get_sta_worst_slack(result.reports, "Minimum Pulse Width Summary")
    assert mpw_slack is not None, (
        f"Missing Minimum Pulse Width Summary; keys={list(result.reports)}"
    )
    assert mpw_slack >= 0.0, f"Negative minimum pulse width slack: {mpw_slack} ns"
