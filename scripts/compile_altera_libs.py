#!/usr/bin/env python3
"""Compile and hash-cache Quartus altera_mf VHDL simulation libraries for GHDL.

Resolves Quartus ``eda/sim_lib`` dynamically (never hardcoding install paths),
compiles ``altera_mf_components.vhd`` and ``altera_mf.vhd`` into
``.cache/ghdl_altera_mf/<hash>/altera_mf``, and invalidates the cache whenever
the GHDL version, VHDL standard, compiler flags, or source file path/mtime/size
changes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CACHE_ROOT = REPO_ROOT / ".cache" / "ghdl_altera_mf"
VALID_STDS = ("08", "93")
ALTERA_MF_SOURCES = ("altera_mf_components.vhd", "altera_mf.vhd")
GHDL_ALTERA_BASE_FLAGS = (
    "--ieee=synopsys",
    "-fexplicit",
    "-frelaxed",
    "--no-vital-checks",
    "-Wno-hide",
)
CACHE_MARKER = ".compiled.json"


@dataclass(frozen=True)
class CompileResult:
    """Result of compiling or reusing a cached ``altera_mf`` library."""

    lib_dir: Path
    cache_key: str
    std: str
    cache_hit: bool
    elapsed_seconds: float


def normalize_std(std: str) -> str:
    """Normalize VHDL standard string to ``'08'`` or ``'93'``."""
    mapping = {
        "08": "08",
        "2008": "08",
        "93": "93",
        "1993": "93",
        "93c": "93",
    }
    normalized = mapping.get(std.strip().lower())
    if normalized is None:
        raise ValueError(
            f"Unsupported VHDL standard {std!r}; expected one of {VALID_STDS}."
        )
    return normalized


def find_ghdl(ghdl: str | None = None) -> str:
    """Locate the GHDL executable or raise FileNotFoundError."""
    candidate = ghdl or os.environ.get("GHDL") or "ghdl"
    resolved = shutil.which(candidate)
    if resolved is None:
        raise FileNotFoundError(
            f"GHDL executable {candidate!r} not found in PATH. "
            "Install GHDL or pass --ghdl / set GHDL."
        )
    return resolved


def get_ghdl_version(ghdl_bin: str) -> str:
    """Return full output of ``ghdl --version``."""
    proc = subprocess.run(
        [ghdl_bin, "--version"],
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def find_quartus_sim_lib(
    quartus_rootdir: str | Path | None = None,
    sim_lib: str | Path | None = None,
) -> Path:
    """Locate Quartus ``eda/sim_lib`` containing ``altera_mf`` VHDL sources.

    Search order:
    1. Explicit ``sim_lib`` argument
    2. Explicit ``quartus_rootdir`` argument (``<root>/eda/sim_lib``)
    3. ``QUARTUS_SIM_LIB`` environment variable
    4. ``QUARTUS_ROOTDIR`` environment variable (``$QUARTUS_ROOTDIR/eda/sim_lib``)
    5. ``quartus_sh`` on ``PATH`` (``<bin>/../eda/sim_lib``)
    """
    candidates: list[tuple[str, Path]] = []
    if sim_lib is not None:
        candidates.append(("--sim-lib", Path(sim_lib)))
    if quartus_rootdir is not None:
        candidates.append(("--quartus-rootdir", Path(quartus_rootdir) / "eda" / "sim_lib"))

    env_sim_lib = os.environ.get("QUARTUS_SIM_LIB")
    if env_sim_lib:
        candidates.append(("QUARTUS_SIM_LIB", Path(env_sim_lib)))

    env_root = os.environ.get("QUARTUS_ROOTDIR")
    if env_root:
        candidates.append(("QUARTUS_ROOTDIR", Path(env_root) / "eda" / "sim_lib"))

    quartus_sh = shutil.which("quartus_sh")
    if quartus_sh:
        candidates.append(
            ("PATH (quartus_sh)", Path(quartus_sh).resolve().parent.parent / "eda" / "sim_lib")
        )

    checked: list[str] = []
    for source_label, path in candidates:
        resolved = path.expanduser()
        checked.append(f"{source_label}={resolved}")
        if resolved.is_dir() and all((resolved / name).is_file() for name in ALTERA_MF_SOURCES):
            return resolved.resolve()

    checked_msg = "; ".join(checked) if checked else "(no candidate paths configured)"
    raise FileNotFoundError(
        "Could not locate Quartus altera_mf VHDL simulation files "
        f"({', '.join(ALTERA_MF_SOURCES)}). Checked: {checked_msg}. "
        "Set QUARTUS_ROOTDIR (or QUARTUS_SIM_LIB) to a valid Quartus installation."
    )


def get_compile_flags(std: str) -> list[str]:
    """Return GHDL analysis flags for compiling ``altera_mf``."""
    norm_std = normalize_std(std)
    return [f"--std={norm_std}", *GHDL_ALTERA_BASE_FLAGS]


def compute_cache_metadata(
    ghdl_version: str,
    std: str,
    flags: Sequence[str],
    source_files: Sequence[Path],
) -> tuple[str, dict]:
    """Compute cache hash key and metadata dictionary."""
    file_entries = []
    for src in source_files:
        st = src.stat()
        file_entries.append(
            {
                "name": src.name,
                "path": str(src.resolve()),
                "size": st.st_size,
                "mtime_ns": st.st_mtime_ns,
            }
        )
    metadata = {
        "schema_version": 1,
        "ghdl_version": ghdl_version,
        "std": normalize_std(std),
        "flags": list(flags),
        "sources": file_entries,
    }
    payload = json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode("utf-8")
    cache_key = hashlib.sha256(payload).hexdigest()[:16]
    return cache_key, metadata


def _is_valid_cache(lib_dir: Path, std: str, expected_metadata: dict) -> bool:
    marker_path = lib_dir / CACHE_MARKER
    cf_path = lib_dir / f"altera_mf-obj{std}.cf"
    if not marker_path.is_file() or not cf_path.is_file() or cf_path.stat().st_size == 0:
        return False
    try:
        stored = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return stored == expected_metadata


def ensure_altera_mf(
    std: str = "08",
    *,
    quartus_rootdir: str | Path | None = None,
    sim_lib: str | Path | None = None,
    cache_dir: str | Path | None = None,
    ghdl: str | None = None,
    force: bool = False,
) -> CompileResult:
    """Ensure ``altera_mf`` is compiled for GHDL and return its workdir info."""
    start = time.monotonic()
    norm_std = normalize_std(std)
    ghdl_bin = find_ghdl(ghdl)
    ghdl_version = get_ghdl_version(ghdl_bin)
    sim_lib_dir = find_quartus_sim_lib(quartus_rootdir=quartus_rootdir, sim_lib=sim_lib)
    source_files = [sim_lib_dir / name for name in ALTERA_MF_SOURCES]
    flags = get_compile_flags(norm_std)

    cache_root = Path(
        cache_dir or os.environ.get("CORSAIR_GHDL_CACHE") or DEFAULT_CACHE_ROOT
    ).expanduser()
    cache_key, metadata = compute_cache_metadata(
        ghdl_version=ghdl_version,
        std=norm_std,
        flags=flags,
        source_files=source_files,
    )
    lib_dir = (cache_root / cache_key / "altera_mf").resolve()

    if not force and _is_valid_cache(lib_dir, norm_std, metadata):
        return CompileResult(
            lib_dir=lib_dir,
            cache_key=cache_key,
            std=norm_std,
            cache_hit=True,
            elapsed_seconds=time.monotonic() - start,
        )

    if lib_dir.exists():
        shutil.rmtree(lib_dir)
    lib_dir.mkdir(parents=True, exist_ok=True)

    try:
        for src in source_files:
            cmd = [
                ghdl_bin,
                "-a",
                *flags,
                "--work=altera_mf",
                f"--workdir={lib_dir}",
                str(src),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            if proc.returncode != 0:
                details = "\n".join(
                    part for part in (proc.stdout.strip(), proc.stderr.strip()) if part
                )
                raise RuntimeError(
                    f"GHDL failed compiling {src} (exit {proc.returncode}):\n{details}"
                )

        cf_path = lib_dir / f"altera_mf-obj{norm_std}.cf"
        if not cf_path.is_file() or cf_path.stat().st_size == 0:
            raise RuntimeError(
                f"Expected GHDL library file {cf_path} was not created."
            )

        (lib_dir / CACHE_MARKER).write_text(
            json.dumps(metadata, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    except Exception:
        shutil.rmtree(lib_dir, ignore_errors=True)
        raise

    return CompileResult(
        lib_dir=lib_dir,
        cache_key=cache_key,
        std=norm_std,
        cache_hit=False,
        elapsed_seconds=time.monotonic() - start,
    )


def _parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compile and hash-cache Quartus altera_mf VHDL library for GHDL."
    )
    parser.add_argument(
        "--std",
        default="08",
        choices=list(VALID_STDS),
        help="VHDL standard to compile for (default: 08).",
    )
    parser.add_argument(
        "--all-stds",
        action="store_true",
        help="Compile for both VHDL-2008 (--std=08) and VHDL-1993 (--std=93).",
    )
    parser.add_argument(
        "--quartus-rootdir",
        type=Path,
        default=None,
        help="Override QUARTUS_ROOTDIR.",
    )
    parser.add_argument(
        "--sim-lib",
        type=Path,
        default=None,
        help="Direct path to Quartus eda/sim_lib directory.",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help=f"Override cache root directory (default: {DEFAULT_CACHE_ROOT}).",
    )
    parser.add_argument(
        "--ghdl",
        default=None,
        help="Path or name of GHDL executable (default: ghdl).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force recompilation even if a valid cache entry exists.",
    )
    parser.add_argument(
        "--print-path",
        action="store_true",
        help="Print only the compiled altera_mf directory path(s) to stdout.",
    )
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: Iterable[str] | None = None) -> int:
    args = _parse_args(argv)
    stds = list(VALID_STDS) if args.all_stds else [args.std]

    try:
        for std in stds:
            result = ensure_altera_mf(
                std=std,
                quartus_rootdir=args.quartus_rootdir,
                sim_lib=args.sim_lib,
                cache_dir=args.cache_dir,
                ghdl=args.ghdl,
                force=args.force,
            )
            if args.print_path:
                print(result.lib_dir)
            else:
                status = "cache hit" if result.cache_hit else "compiled"
                print(
                    f"[altera_mf --std={result.std}] {status} "
                    f"(key={result.cache_key}, {result.elapsed_seconds:.2f}s): "
                    f"{result.lib_dir}"
                )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
