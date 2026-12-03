# Corsair (Fork — Native Dual-Port RAM Support)

> [!NOTE]
> **Fork & Disclaimer:** This repository is an independent **fork** of [esynr3z/corsair](https://github.com/esynr3z/corsair) (`v1.0.4`). Because upstream Corsair `1.x` is frozen, this fork continues the `1.x` codebase specifically to support **memory-mapped 32-bit true dual-port RAM regions** (Altera/Intel `altsyncram` over Avalon-MM) alongside conventional control and status registers (CSRs). It is maintained for this use case and is not an official release of or affiliated with the upstream Corsair project.

![corsair_logo](docs/img/logo.png)

Corsair is a tool that makes it easy to create and maintain control and status register (CSR) and memory maps for HDL projects. It allows you to describe your register map—including shared dual-port RAM regions—in a single file and generate HDL code, software accessors, headers, and documentation, eliminating mismatches between hardware, software, and documentation.

![corsair_flow](docs/img/corsair_flow.png)

## Features

- **Human-readable input formats**: YAML, JSON, or plain text table (`txt` for register-only maps)
- **Native dual-port RAM regions (`type: ram`)**: Describe 32-bit Altera true dual-port (`altsyncram`) RAM blocks alongside CSRs in the same YAML/JSON map, with explicit or auto-incremented addresses and unified overlap, alignment, and address-width validation
- **HDL code generation**:
  - **VHDL**: Register maps (AXI-Lite, APB, Avalon-MM, LocalBus) plus unified **Avalon-MM CSR + RAM** generation embedding a parameterized `<module>_tdp_ram` wrapper (`BIDIR_DUAL_PORT`, configurable `DEVICE_FAMILY`, 4-bit byte enables on Port A, and a 4-signal synchronous FPGA-side Port B). Register-only VHDL remains unchanged with zero `altera_mf` dependency
  - **Verilog / SystemVerilog**: Register maps, Verilog headers, and SystemVerilog packages (register-only maps)
- **Software generation**: Python module (including `_RamRegion` word/block/slice accessors and address/depth/size constants for RAM regions) and C header (register-only maps)
- **Documentation generation**: Markdown (with unified address-range summary table, per-RAM interface/timing sections, and WaveDrom register diagrams) and AsciiDoc (register-only maps)
- **Extensibility & API**: Custom generators and programmatic workflows via `corsair.RegisterMap`, `corsair.Register`, `corsair.Ram`, `corsair.BitField`, and `corsair.EnumValue`

Core Corsair documentation is available in [`docs/`](docs/) and on [ReadTheDocs.io](https://corsair.readthedocs.io) (upstream).

## Install & Setup

This repository uses [`uv`](https://docs.astral.sh/uv/) with Python `3.13` (pinned in `.python-version`, required for `cocotb 2.1.0` compatibility; pure-Python usage supports Python `>=3.10,<3.15`):

```sh
uv sync --python 3.13
```

Run Corsair directly from the workspace with:

```sh
uv run --python 3.13 python -m corsair -h
```

Or install locally into a Python environment:

```sh
python3 -m pip install -e .
```

## Quick start

To scaffold a register-only template (`json`, `yaml`, or `txt`):

```sh
corsair -t yaml
```

This generates a register map (`regs.yaml`) and a configuration file (`csrconfig`). A minimal register entry in YAML looks like:

```yaml
regmap:
-   name: CTRL
    description: Control register
    address: 8
    bitfields:
    -   name: BAUD
        description: Baudrate value
        reset: 0
        width: 2
        lsb: 0
        access: rw
        hardware: o
        enums:
        -   name: B9600
            description: 9600 baud
            value: 0
        -   name: B38400
            description: 38400 baud
            value: 1
        -   name: B115200
            description: 115200 baud
            value: 2
```

Run Corsair in the directory containing `csrconfig` to generate all configured targets:

```sh
corsair
```

See [docs/regmap.rst](docs/regmap.rst) and [docs/config.rst](docs/config.rst) for full schema and configuration details.

## Memory-Mapped Dual-Port RAM Regions

### YAML / JSON Schema

Add `type: ram` entries directly inside `regmap:` interleaved with conventional registers (entries omitting `type` or using `type: register` remain CSRs):

```yaml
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

  - name: SAMPLE_RAM
    type: ram
    description: Shared sample memory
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
```

| Field | Required | Description |
| :--- | :--- | :--- |
| `type` | Yes (`ram`) | Marks the entry as a memory-mapped RAM region |
| `name` | Yes | Unique legal VHDL/Python identifier across all registers and RAMs |
| `description` | No | Optional text description |
| `address` | Conditional | 4-byte-aligned base byte offset; may be omitted when `address_increment` is enabled in `csrconfig` |
| `depth` | Yes | Number of 32-bit words (any positive integer `>= 1`, including non-power-of-two and `1`) |

- Word width is fixed at **32 bits** (4 bytes); word `i` maps to byte offset `address + 4 * i` (`0 <= i < depth`), occupying `depth * 4` bytes (`address .. address + depth * 4 - 1`).
- RAM entries cannot declare `bitfields`. No size-alignment is required, and non-power-of-two depths do not alias out-of-range addresses.

### Configuration (`csrconfig`)

```ini
[globcfg]
base_address = 0
data_width = 32
address_width = 16
register_reset = sync_pos
address_increment = none
address_alignment = data_width
regmap_path = regs.yaml

[vhdl_module]
path = hw/regs.vhd
read_filler = 0
interface = amm
device_family = Cyclone V
generator = Vhdl

[py]
path = sw/regs.py
generator = Python

[md_doc]
path = doc/regs.md
title = Register map with RAM regions
print_images = True
image_dir = md_img
print_conventions = True
generator = Markdown
```

### Generator Compatibility

| Generator | RAM Support | Notes |
| :--- | :--- | :--- |
| `Yaml`, `Json` | Yes | Full lossless round-trip serialization (`type: ram`) |
| `Vhdl` | Yes | Requires `interface = amm` and `data_width = 32`; supports `device_family` (default `Cyclone V`) |
| `Python` | Yes | Requires `data_width = 32`; generates `_RamRegion` accessors and constants |
| `Markdown` | Yes | Unified summary table + per-RAM sections; WaveDrom SVGs generated for registers only |
| `Verilog`, `VerilogHeader`, `CHeader`, `SystemVerilogPackage`, `Txt`, `Asciidoc` | No | Fail fast with `ValueError` when RAM regions are present |

### Generated Hardware Interface (VHDL / Avalon-MM)

When a map contains at least one RAM region, `Vhdl` emits a parameterized `<module>_tdp_ram` wrapper (instantiating `altera_mf.altera_mf_components.altsyncram` in single-clock `BIDIR_DUAL_PORT` mode) at the top of the generated `.vhd` file and exposes a `DEVICE_FAMILY` generic on the top entity:

- **Software side (Port A — Avalon-MM)**: 32-bit word R/W with 4-bit `byteenable`, unified 1-outstanding-read controller across CSRs and RAMs, 0-wait RAM writes when idle, and 1-cycle synchronous read latency.
- **FPGA fabric side (Port B)**: 4 synchronous ports per RAM (`clk` rising edge, continuous 1-cycle synchronous read):
  - `ram_<name>_addr` (`in`, `max(1, ceil(log2(depth)))` bits, zero-based word index)
  - `ram_<name>_wdata` (`in`, 32 bits)
  - `ram_<name>_rdata` (`out`, 32 bits)
  - `ram_<name>_we` (`in`, 1 bit)
- **Reset & concurrent access**: Memory initializes to `0` on FPGA configuration (`power_up_uninitialized = "FALSE"`). Runtime `rst` resets the Avalon-MM controller and blocks Port A writes while preserving RAM contents and without gating Port B. Simultaneous Port A/B accesses to different addresses and simultaneous reads of the same address work cleanly (`NEW_DATA_NO_NBE_READ` same-port, `DONT_CARE` mixed-port).
- **Device family note**: Verified end-to-end on **Cyclone V** (`altsyncram` -> M10K true dual-port single-clock blocks). Newer families requiring `altera_syncram` (e.g., Stratix 10 / Agilex) are outside the scope of `altsyncram`.

### Generated Python Accessor

Generated Python modules expose RAM metadata constants (`<RAM>_ADDR`, `<RAM>_DEPTH`, `<RAM>_SIZE`, `<RAM>_END_ADDR`) and a `_RamRegion` property on `RegMap`:

```python
rmap = RegMap(bus_if)
rmap.sample_ram[0] = 0x12345678
val = rmap.sample_ram.read(0)
rmap.sample_ram.write_block(0, [1, 2, 3, 4])
words = rmap.sample_ram[0:4]
```

## Examples

RAM-enabled examples:

- [`examples/regmap_ram_yaml/`](examples/regmap_ram_yaml/) — Mixed CSR + multi-RAM example (`CTRL`, `SAMPLE_RAM` 1024 words, `STATUS`, `CONFIG_RAM` 256 words) generating Avalon-MM VHDL, Python, and Markdown.
- [`examples/ram_demo/`](examples/ram_demo/) — End-to-end VHDL DSP design ([`simple_dsp.vhd`](examples/ram_demo/hw/simple_dsp.vhd)) and GHDL testbench ([`tb_simple_dsp.vhd`](examples/ram_demo/tb/tb_simple_dsp.vhd)) using explicit RAM addressing (`make build`, `make sim`, `make waves`).
- [`examples/ram_auto_addr/`](examples/ram_auto_addr/) — Same DSP design and testbench using tightly packed implied addresses (`address_increment = data_width`).

Register-only examples are also available in [`examples/regmap_yaml/`](examples/regmap_yaml/), [`examples/regmap_json/`](examples/regmap_json/), [`examples/regmap_txt/`](examples/regmap_txt/), [`examples/custom_generator/`](examples/custom_generator/), and [`examples/api/`](examples/api/).

## Verification & Testing

Tests are organized by tool requirements via `pytest` markers (always pass `--ignore=tests/hdl` to skip legacy ModelSim/Vivado tests):

```sh
# 1. Pure-Python data model, YAML/JSON, generator, example, and cross-format tests
uv run --python 3.13 pytest -m "not hdl and not quartus" --ignore=tests/hdl

# 2. Register-only GHDL + cocotb Avalon-MM regression (requires GHDL, no Quartus needed)
uv run --python 3.13 pytest -m "hdl and not altera" --ignore=tests/hdl

# 3. Full CSR + RAM GHDL + cocotb deterministic & randomized scoreboard tests
#    (requires GHDL + $QUARTUS_ROOTDIR; auto-compiles & caches altera_mf)
uv run --python 3.13 pytest -m "hdl and altera" --ignore=tests/hdl

# 4. Quartus Prime Lite Cyclone V synthesis, fitting & STA verification
#    (requires Quartus CLI tools in $QUARTUS_ROOTDIR/bin)
uv run --python 3.13 pytest -m quartus --ignore=tests/hdl
```

Additional utilities:
- Pre-compile and cache Quartus `altera_mf` for GHDL manually with `uv run --python 3.13 python scripts/compile_altera_libs.py` (reads `$QUARTUS_ROOTDIR`, caches under `.cache/ghdl_altera_mf/`).
- Set `CORSAIR_WAVES=1` when running GHDL/cocotb tests to capture `.ghw` waveforms.

## License

Corsair is licensed under the [MIT License](LICENSE.txt).
