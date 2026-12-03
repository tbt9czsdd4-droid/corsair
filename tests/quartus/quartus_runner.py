"""Reusable Quartus Prime Lite CLI synthesis/fitting/STA runner and report parser."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

QUARTUS_DIR = Path(__file__).resolve().parent
TCL_DIR = QUARTUS_DIR / "tcl"
SETUP_PROJECT_TCL = TCL_DIR / "setup_project.tcl"
EXTRACT_REPORTS_TCL = TCL_DIR / "extract_reports.tcl"

REQUIRED_TOOLS = ("quartus_sh", "quartus_map", "quartus_fit", "quartus_sta")


@dataclass
class QuartusFlowResult:
    """Outputs and extracted reports from a full Quartus CLI compilation flow."""

    work_dir: Path
    project_name: str
    family: str
    device: str
    steps: dict[str, subprocess.CompletedProcess[str]]
    reports: dict[str, list[list[str]]]
    map_rpt: str
    fit_rpt: str
    sta_rpt: str


def find_quartus_bin_dir(quartus_rootdir: str | Path | None = None) -> Path:
    """Locate Quartus Prime ``bin/`` directory dynamically or raise FileNotFoundError."""
    candidates: list[tuple[str, Path]] = []
    if quartus_rootdir is not None:
        candidates.append(("quartus_rootdir", Path(quartus_rootdir) / "bin"))

    env_root = os.environ.get("QUARTUS_ROOTDIR")
    if env_root:
        candidates.append(("QUARTUS_ROOTDIR", Path(env_root) / "bin"))

    quartus_sh = shutil.which("quartus_sh")
    if quartus_sh:
        candidates.append(("PATH (quartus_sh)", Path(quartus_sh).resolve().parent))

    checked: list[str] = []
    for label, bin_dir in candidates:
        resolved = bin_dir.expanduser()
        checked.append(f"{label}={resolved}")
        if resolved.is_dir() and all((resolved / tool).is_file() for tool in REQUIRED_TOOLS):
            return resolved.resolve()

    checked_msg = "; ".join(checked) if checked else "(no candidate paths configured)"
    raise FileNotFoundError(
        "Could not locate Quartus Prime CLI tools "
        f"({', '.join(REQUIRED_TOOLS)}). Checked: {checked_msg}. "
        "Set QUARTUS_ROOTDIR to a valid Quartus Prime installation."
    )


def _run_step(
    cmd: Sequence[str],
    cwd: Path,
    step_name: str,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        list(cmd),
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Quartus step '{step_name}' failed (exit {proc.returncode}): "
            f"{' '.join(cmd)}\n--- STDOUT ---\n{proc.stdout}\n--- STDERR ---\n{proc.stderr}"
        )
    return proc


def extract_vhdl_entity_ports(
    vhdl_files: Sequence[Path],
    entity_name: str,
    *,
    exclude: Sequence[str] = ("clk",),
) -> list[str]:
    """Extract top-level port names from ``entity_name`` in ``vhdl_files``."""
    excluded = {name.lower() for name in exclude}
    entity_re = re.compile(
        rf"\bentity\s+{re.escape(entity_name)}\s+is\b(.*?)\bend(?:\s+entity)?(?:\s+{re.escape(entity_name)})?\s*;",
        re.IGNORECASE | re.DOTALL,
    )
    for vhdl_path in vhdl_files:
        raw = Path(vhdl_path).read_text(encoding="utf-8")
        # Strip single-line VHDL comments
        cleaned = re.sub(r"--[^\n]*", "", raw)
        match = entity_re.search(cleaned)
        if not match:
            continue
        body = match.group(1)
        port_match = re.search(r"\bport\s*\(", body, re.IGNORECASE)
        if not port_match:
            return []
        # Find matching closing parenthesis for port(...)
        idx = port_match.end()
        depth = 1
        while idx < len(body) and depth > 0:
            ch = body[idx]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            idx += 1
        port_block = body[port_match.end() : idx - 1]
        ports: list[str] = []
        for decl in port_block.split(";"):
            if ":" not in decl:
                continue
            lhs = decl.split(":", 1)[0]
            for ident in lhs.split(","):
                name = ident.strip()
                if name and name.lower() not in excluded:
                    ports.append(name)
        return ports
    raise ValueError(f"Could not find VHDL entity '{entity_name}' in {[str(f) for f in vhdl_files]}")


def run_quartus_flow(
    work_dir: Path,
    project_name: str,
    top_entity: str,
    vhdl_files: Sequence[Path],
    sdc_content: str,
    *,
    family: str = "Cyclone V",
    preferred_part: str = "5CSEMA5F31C6",
    virtual_pins: Sequence[str] | None = None,
    clock_ports: Sequence[str] = ("clk",),
    quartus_rootdir: str | Path | None = None,
) -> QuartusFlowResult:
    """Run Quartus setup -> map -> fit -> sta -> report extraction in ``work_dir``."""
    bin_dir = find_quartus_bin_dir(quartus_rootdir=quartus_rootdir)
    work_dir = work_dir.resolve()
    work_dir.mkdir(parents=True, exist_ok=True)

    sdc_path = work_dir / f"{project_name}.sdc"
    sdc_path.write_text(sdc_content, encoding="utf-8")

    reports_json = work_dir / f"{project_name}_reports.json"

    if virtual_pins is None:
        resolved_vpins = extract_vhdl_entity_ports(
            vhdl_files, top_entity, exclude=clock_ports
        )
    else:
        resolved_vpins = list(virtual_pins)
    virtual_pins_csv = ",".join(resolved_vpins) if resolved_vpins else "NONE"

    steps: dict[str, subprocess.CompletedProcess[str]] = {}
    steps["setup"] = _run_step(
        [
            str(bin_dir / "quartus_sh"),
            "-t",
            str(SETUP_PROJECT_TCL),
            project_name,
            top_entity,
            family,
            preferred_part,
            str(sdc_path),
            virtual_pins_csv,
            *(str(Path(f).resolve()) for f in vhdl_files),
        ],
        cwd=work_dir,
        step_name="setup",
    )

    device = preferred_part
    for line in steps["setup"].stdout.splitlines():
        if line.startswith("CORSAIR_QUARTUS_DEVICE="):
            device = line.split("=", 1)[1].strip()

    steps["map"] = _run_step(
        [str(bin_dir / "quartus_map"), project_name],
        cwd=work_dir,
        step_name="map",
    )
    steps["fit"] = _run_step(
        [str(bin_dir / "quartus_fit"), project_name],
        cwd=work_dir,
        step_name="fit",
    )
    steps["sta"] = _run_step(
        [str(bin_dir / "quartus_sta"), project_name],
        cwd=work_dir,
        step_name="sta",
    )
    steps["extract"] = _run_step(
        [
            str(bin_dir / "quartus_sh"),
            "-t",
            str(EXTRACT_REPORTS_TCL),
            project_name,
            str(reports_json),
        ],
        cwd=work_dir,
        step_name="extract",
    )

    extracted = json.loads(reports_json.read_text(encoding="utf-8"))
    panels: dict[str, list[list[str]]] = extracted["panels"]

    def _read_opt(name: str) -> str:
        path = work_dir / name
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

    return QuartusFlowResult(
        work_dir=work_dir,
        project_name=project_name,
        family=family,
        device=device,
        steps=steps,
        reports=panels,
        map_rpt=_read_opt(f"{project_name}.map.rpt"),
        fit_rpt=_read_opt(f"{project_name}.fit.rpt"),
        sta_rpt=_read_opt(f"{project_name}.sta.rpt"),
    )


def parse_kv_panel(rows: Sequence[Sequence[str]]) -> dict[str, str]:
    """Parse a two-column Quartus Summary panel into ``{key: value}``."""
    out: dict[str, str] = {}
    for row in rows:
        if len(row) >= 2 and row[0].strip():
            out[row[0].strip()] = row[1].strip()
    return out


def parse_table_panel(rows: Sequence[Sequence[str]]) -> list[dict[str, str]]:
    """Parse a header-row Quartus report table into a list of dicts."""
    if not rows:
        return []
    headers = [cell.strip() for cell in rows[0]]
    records: list[dict[str, str]] = []
    for row in rows[1:]:
        if not any(cell.strip() for cell in row):
            continue
        record = {}
        for idx, header in enumerate(headers):
            if header:
                record[header] = row[idx].strip() if idx < len(row) else ""
        records.append(record)
    return records


def parse_int_metric(value: str) -> int:
    """Extract the leading integer from Quartus metric strings like ``'42,400 / 4,065,280 ( 1 % )'``."""
    match = re.search(r"([0-9][0-9,]*)", value)
    if not match:
        raise ValueError(f"Could not parse integer metric from {value!r}")
    return int(match.group(1).replace(",", ""))


def parse_quartus_message_counts(output: str) -> tuple[int, int]:
    """Parse ``(errors, warnings)`` from Quartus CLI summary output."""
    match = re.search(
        r"was successful\.\s+(\d+)\s+errors?,\s+(\d+)\s+warnings?",
        output,
    )
    if match:
        return int(match.group(1)), int(match.group(2))
    errors = len(re.findall(r"(?m)^\s*Error\s*\(\d+\):", output))
    warnings = len(re.findall(r"(?m)^\s*(?:Critical\s+)?Warning\s*\(\d+\):", output))
    return errors, warnings


def find_inferred_latches(map_rpt: str) -> list[str]:
    """Return any inferred-latch warning lines found in ``.map.rpt``."""
    return [
        line.strip()
        for line in map_rpt.splitlines()
        if "10631" in line or "inferring latch" in line.lower()
    ]


def get_sta_worst_slack(
    reports: dict[str, list[list[str]]],
    summary_kind: str,
) -> float | None:
    """Return minimum slack (ns) across all Timing Analyzer panels matching ``summary_kind``."""
    slacks: list[float] = []
    for panel_name, rows in reports.items():
        if not panel_name.startswith("Timing Analyzer||"):
            continue
        if summary_kind not in panel_name:
            continue
        for rec in parse_table_panel(rows):
            slack_str = rec.get("Slack", "")
            if slack_str:
                try:
                    slacks.append(float(slack_str))
                except ValueError:
                    pass
    return min(slacks) if slacks else None
