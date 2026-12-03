#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Generator tests for RAM-enabled register maps (Markdown, Python, VHDL)."""

import importlib.util
import re
from pathlib import Path
import pytest
from corsair import BitField, EnumValue, Ram, Register, RegisterMap, config, generators, utils


REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def reset_globcfg():
    """Ensure every test starts and finishes with default global configuration."""
    config.set_globcfg(config.default_globcfg())
    yield
    config.set_globcfg(config.default_globcfg())


def _gfm_slug(heading):
    """Compute GitHub-Flavored Markdown anchor slug for a heading."""
    slug = heading.strip().lower()
    slug = re.sub(r'[^a-z0-9_ -]', '', slug)
    slug = slug.replace(' ', '-')
    return slug


def _extract_h2_headings(md_text):
    """Return list of H2 heading titles in document order."""
    return [line[3:].strip() for line in md_text.splitlines() if line.startswith('## ')]


def _extract_anchor_links(md_text):
    """Return list of (label, anchor) tuples for all internal Markdown links (#anchor)."""
    return re.findall(r'\[([^\]]+)\]\(#([^)]+)\)', md_text)


def _extract_section(md_text, heading):
    """Extract text of an H2 section starting at `## <heading>` until the next `## ` or EOF."""
    marker = f'## {heading}\n'
    start = md_text.index(marker)
    rest = md_text[start + len(marker):]
    next_h2 = re.search(r'^## ', rest, flags=re.MULTILINE)
    return rest[:next_h2.start()] if next_h2 else rest


def _make_mixed_rmap():
    """Build an interleaved CSR + multi-RAM register map."""
    rmap = RegisterMap()

    r_ctrl = Register('CTRL', 'Control register', 0x0000)
    bf_en = BitField('ENABLE', 'Enable processing', reset=0, width=1, lsb=0, access='rw', hardware='o')
    bf_mode = BitField('MODE', 'Operating mode', reset=0, width=2, lsb=4, access='rw', hardware='o')
    bf_mode.add_enums([
        EnumValue('IDLE', 0, 'Idle mode'),
        EnumValue('RUN', 1, 'Run mode'),
    ])
    r_ctrl.add_bitfields([bf_en, bf_mode])

    r_status = Register('STATUS', 'Status register', 0x2000)
    r_status.add_bitfields(
        BitField('READY', 'Processing ready', reset=1, width=1, lsb=0, access='ro', hardware='i')
    )

    rmap.add_registers([r_status, r_ctrl])  # intentionally out of order
    rmap.add_rams([
        Ram('CONFIG_RAM', 'Shared configuration memory', 0x3000, 256),
        Ram('SAMPLE_RAM', 'Shared sample memory', 0x1000, 1024),
    ])
    return rmap


# ---------------------------------------------------------------------------
# Phase 4: Markdown generator & Wavedrom guard
# ---------------------------------------------------------------------------

class TestMarkdownRam:
    """Tests for generators.Markdown with register-only, mixed, and RAM-only maps."""

    def test_register_only_byte_for_byte_matches_baseline_example(self, tmp_path):
        """Register-only Markdown output must be byte-for-byte identical to baseline."""
        cfg, targets = config.read_csrconfig(str(REPO_ROOT / 'examples' / 'regmap_yaml' / 'csrconfig'))
        config.set_globcfg(cfg)

        rmap = RegisterMap()
        rmap.read_file(str(REPO_ROOT / 'examples' / 'regmap_yaml' / 'regs.yaml'))

        out_md = tmp_path / 'regs.md'
        generators.Markdown(rmap, str(out_md), print_images=True, image_dir='md_img').generate()

        expected_bytes = (REPO_ROOT / 'examples' / 'regmap_yaml' / 'doc' / 'regs.md').read_bytes()
        assert out_md.read_bytes() == expected_bytes

        img_dir = tmp_path / 'md_img'
        assert img_dir.is_dir()
        expected_svgs = sorted(f'{reg.name.lower()}.svg' for reg in rmap.regs)
        assert sorted(p.name for p in img_dir.iterdir()) == expected_svgs

    def test_register_only_template_keeps_legacy_summary_columns(self, tmp_path):
        """Register-only maps keep the legacy 3-column summary table."""
        rmap = utils.create_template()
        out_md = tmp_path / 'regs.md'
        generators.Markdown(rmap, str(out_md), print_images=False).generate()
        text = out_md.read_text()

        assert '| Name                     | Address    | Description |' in text
        assert '| Address range' not in text
        assert 'Back to [Register map](#register-map-summary).' in text
        assert not (tmp_path / 'regs_img').exists()

    def test_mixed_interleaved_summary_sections_anchors_and_svgs(self, tmp_path):
        """Mixed CSR+RAM map renders unified summary, interleaved sections, valid anchors, and reg-only SVGs."""
        rmap = _make_mixed_rmap()
        out_md = tmp_path / 'mixed.md'
        generators.Markdown(rmap, str(out_md), print_images=True, image_dir='mixed_img').generate()
        text = out_md.read_text()

        # Heading & summary table columns
        h2_headings = _extract_h2_headings(text)
        assert h2_headings == [
            'Conventions',
            'Register map summary',
            'CTRL',
            'SAMPLE_RAM',
            'STATUS',
            'CONFIG_RAM',
        ]

        summary = _extract_section(text, 'Register map summary')
        assert 'Base address: 0x00000000' in summary
        header_line = next(line for line in summary.splitlines() if line.startswith('| Address range'))
        cols = [c.strip() for c in header_line.strip('|').split('|')]
        assert cols == ['Address range', 'Name', 'Type', 'Size', 'Description']

        # Summary rows in ascending address order
        table_rows = [
            line for line in summary.splitlines()
            if line.startswith('| 0x')
        ]
        assert len(table_rows) == 4
        assert '0x0000..0x0003' in table_rows[0] and '[CTRL](#ctrl)' in table_rows[0] and '| Register ' in table_rows[0] and '4 B' in table_rows[0]
        assert '0x1000..0x1fff' in table_rows[1] and '[SAMPLE_RAM](#sample_ram)' in table_rows[1] and '| RAM ' in table_rows[1] and '4096 B (1024 x 32b)' in table_rows[1]
        assert '0x2000..0x2003' in table_rows[2] and '[STATUS](#status)' in table_rows[2] and '| Register ' in table_rows[2] and '4 B' in table_rows[2]
        assert '0x3000..0x33ff' in table_rows[3] and '[CONFIG_RAM](#config_ram)' in table_rows[3] and '| RAM ' in table_rows[3] and '1024 B (256 x 32b)' in table_rows[3]

        # All internal anchor links resolve to real H2 headings
        valid_slugs = {_gfm_slug(h) for h in h2_headings}
        links = _extract_anchor_links(text)
        assert len(links) == 8  # 4 summary links + 4 back-links
        for label, anchor in links:
            assert anchor in valid_slugs, f"Broken anchor '#{anchor}' for link [{label}]"

        # Register sections keep WaveDrom images, bitfields, and enums
        ctrl_sec = _extract_section(text, 'CTRL')
        assert '![ctrl](mixed_img/ctrl.svg)' in ctrl_sec
        assert 'Address offset: 0x0000' in ctrl_sec
        assert 'Enumerated values for CTRL.MODE.' in ctrl_sec
        assert 'Back to [Register map](#register-map-summary).' in ctrl_sec

        status_sec = _extract_section(text, 'STATUS')
        assert '![status](mixed_img/status.svg)' in status_sec
        assert 'Address offset: 0x2000' in status_sec
        assert 'Reset value: 0x00000001' in status_sec

        # SAMPLE_RAM section completeness
        sample_sec = _extract_section(text, 'SAMPLE_RAM')
        assert 'Shared sample memory' in sample_sec
        assert '`0x1000`' in sample_sec
        assert '`0x1ffc`' in sample_sec
        assert '`0x1000..0x1fff`' in sample_sec
        assert '1024 words' in sample_sec
        assert '32 bits (4 bytes)' in sample_sec
        assert '4096 bytes' in sample_sec
        assert '`rw`' in sample_sec and 'byteenable[3:0]' in sample_sec
        assert '`byte_offset(i) = 0x1000 + 4 * i`' in sample_sec
        assert '`0 <= i < 1024`' in sample_sec
        assert '`ram_sample_ram_addr`' in sample_sec and '10 (`[9:0]`)' in sample_sec and '`0..1023`' in sample_sec
        assert '`ram_sample_ram_wdata`' in sample_sec and '32 (`[31:0]`)' in sample_sec
        assert '`ram_sample_ram_rdata`' in sample_sec and '1-cycle latency' in sample_sec
        assert '`ram_sample_ram_we`' in sample_sec
        assert 'outdata_reg_a/b = "UNREGISTERED"' in sample_sec
        assert 'power_up_uninitialized = "FALSE"' in sample_sec
        assert 'preserving RAM contents' in sample_sec
        assert 'NEW_DATA_NO_NBE_READ' in sample_sec
        assert 'DONT_CARE' in sample_sec
        assert 'Simultaneous writes' in sample_sec
        assert '.svg' not in sample_sec
        assert 'Back to [Register map](#register-map-summary).' in sample_sec

        # CONFIG_RAM section specifics
        config_sec = _extract_section(text, 'CONFIG_RAM')
        assert '`0x3000`' in config_sec
        assert '`0x33fc`' in config_sec
        assert '`0x3000..0x33ff`' in config_sec
        assert '256 words' in config_sec
        assert '1024 bytes' in config_sec
        assert '`ram_config_ram_addr`' in config_sec and '8 (`[7:0]`)' in config_sec and '`0..255`' in config_sec
        assert '.svg' not in config_sec

        # WaveDrom SVGs strictly for registers
        img_dir = tmp_path / 'mixed_img'
        assert img_dir.is_dir()
        assert sorted(p.name for p in img_dir.iterdir()) == ['ctrl.svg', 'status.svg']

    def test_ram_only_map_skips_imgdir_and_handles_edge_depths(self, tmp_path):
        """RAM-only map renders unified summary & RAM sections without creating imgdir."""
        rmap = RegisterMap()
        rmap.add_rams([
            Ram('TINY_RAM', 'Single-word scratchpad', 0x0000, 1),
            Ram('ODD_RAM', 'Non-power-of-two buffer', 0x0004, 300),
        ])

        out_md = tmp_path / 'ram_only.md'
        img_dir = tmp_path / 'ram_only_img'
        generators.Markdown(rmap, str(out_md), print_images=True, image_dir='ram_only_img').generate()
        text = out_md.read_text()

        # Wavedrom guard: imgdir must NOT be created when rmap.regs is empty
        assert not img_dir.exists()
        assert '.svg' not in text

        h2_headings = _extract_h2_headings(text)
        assert h2_headings == ['Conventions', 'Register map summary', 'TINY_RAM', 'ODD_RAM']

        # Valid anchors
        valid_slugs = {_gfm_slug(h) for h in h2_headings}
        links = _extract_anchor_links(text)
        assert len(links) == 4
        for _, anchor in links:
            assert anchor in valid_slugs

        # depth=1 edge case
        tiny_sec = _extract_section(text, 'TINY_RAM')
        assert '| Depth                    | 1 word |' in tiny_sec
        assert '| Base address offset      | `0x0000` |' in tiny_sec
        assert '| Last word address offset | `0x0000` |' in tiny_sec
        assert '| Byte address range       | `0x0000..0x0003` |' in tiny_sec
        assert '| Total size               | 4 bytes |' in tiny_sec
        assert '`ram_tiny_ram_addr`' in tiny_sec and '1 (`[0:0]`)' in tiny_sec and 'drive `"0"`' in tiny_sec

        # depth=300 non-power-of-two & adjacent unaligned base edge case
        odd_sec = _extract_section(text, 'ODD_RAM')
        assert '| Depth                    | 300 words |' in odd_sec
        assert '| Base address offset      | `0x0004` |' in odd_sec
        assert '| Last word address offset | `0x04b0` |' in odd_sec
        assert '| Byte address range       | `0x0004..0x04b3` |' in odd_sec
        assert '| Total size               | 1200 bytes |' in odd_sec
        assert '`ram_odd_ram_addr`' in odd_sec and '9 (`[8:0]`)' in odd_sec and '`0..299`' in odd_sec

    def test_options_print_images_false_conventions_title_base_and_addr_width(self, tmp_path):
        """Markdown honors print_images='false'/False, print_conventions=False, title, base_address, and address_width."""
        cfg = config.default_globcfg()
        cfg['base_address'] = 0x40000000
        cfg['address_width'] = 32
        config.set_globcfg(cfg)

        rmap = _make_mixed_rmap()
        out_md = tmp_path / 'custom.md'
        generators.Markdown(
            rmap,
            str(out_md),
            title='DSP Subsystem Map',
            print_images='false',
            image_dir='no_img',
            print_conventions=False,
        ).generate()
        text = out_md.read_text()

        assert not (tmp_path / 'no_img').exists()
        assert '.svg' not in text
        assert text.startswith('# DSP Subsystem Map\n')
        assert '## Conventions' not in text
        assert 'Base address: 0x40000000' in text
        assert '0x00001000..0x00001fff' in text
        assert '`0x00001ffc`' in text

    def test_yaml_to_markdown_end_to_end(self, tmp_path):
        """Mixed CSR+RAM YAML parses and generates valid Markdown with anchors and reg-only SVGs."""
        yaml_path = tmp_path / 'map.yaml'
        yaml_path.write_text(
            "regmap:\n"
            "  - name: CTRL\n"
            "    description: Control register\n"
            "    address: 0x0000\n"
            "    bitfields:\n"
            "      - name: EN\n"
            "        description: Enable\n"
            "        reset: 0\n"
            "        width: 1\n"
            "        lsb: 0\n"
            "        access: rw\n"
            "        hardware: o\n"
            "  - name: DATA_RAM\n"
            "    type: ram\n"
            "    description: Shared data buffer\n"
            "    address: 0x0100\n"
            "    depth: 64\n"
        )
        rmap = RegisterMap()
        rmap.read_file(str(yaml_path))

        out_md = tmp_path / 'map.md'
        generators.Markdown(rmap, str(out_md), print_images=True, image_dir='img').generate()
        text = out_md.read_text()

        assert _extract_h2_headings(text) == ['Conventions', 'Register map summary', 'CTRL', 'DATA_RAM']
        assert '0x0100..0x01ff' in text
        assert '256 B (64 x 32b)' in text
        assert '`ram_data_ram_addr`' in text and '6 (`[5:0]`)' in text
        assert sorted(p.name for p in (tmp_path / 'img').iterdir()) == ['ctrl.svg']


class TestWavedromGuard:
    """Direct unit tests for Wavedrom.draw_regs empty-registers guard."""

    def test_draw_regs_empty_rmap_does_not_create_dir(self, tmp_path):
        rmap = RegisterMap()
        img_dir = tmp_path / 'empty_img'
        generators.Wavedrom().draw_regs(img_dir, rmap)
        assert not img_dir.exists()

    def test_draw_regs_ram_only_rmap_does_not_create_dir(self, tmp_path):
        rmap = RegisterMap()
        rmap.add_rams(Ram('BUF', 'Buffer', 0x0, 16))
        img_dir = tmp_path / 'ram_img'
        generators.Wavedrom().draw_regs(img_dir, rmap)
        assert not img_dir.exists()

    def test_draw_regs_mixed_rmap_draws_only_registers(self, tmp_path):
        rmap = _make_mixed_rmap()
        img_dir = tmp_path / 'mixed_img'
        generators.Wavedrom().draw_regs(img_dir, rmap)
        assert img_dir.is_dir()
        assert sorted(p.name for p in img_dir.iterdir()) == ['ctrl.svg', 'status.svg']


# ---------------------------------------------------------------------------
# Phase 5: Python generator & _RamRegion runtime execution
# ---------------------------------------------------------------------------

def _import_generated_py(py_path, module_name):
    """Dynamically load a generated Python register-map module from disk."""
    spec = importlib.util.spec_from_file_location(module_name, str(py_path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _MockBus:
    """In-memory mock bus backend recording all read/write transactions."""

    def __init__(self, initial=None):
        self.mem = dict(initial or {})
        self.log = []

    def read(self, addr):
        val = self.mem.get(addr, 0)
        self.log.append(('r', addr, val))
        return val

    def write(self, addr, val):
        self.mem[addr] = val
        self.log.append(('w', addr, val))


class TestPythonRam:
    """Tests for generators.Python with register-only, mixed, and RAM-only maps."""

    def test_register_only_byte_for_byte_matches_baseline_example(self, tmp_path):
        """Register-only Python output must be byte-for-byte identical to baseline."""
        cfg, _ = config.read_csrconfig(str(REPO_ROOT / 'examples' / 'regmap_yaml' / 'csrconfig'))
        config.set_globcfg(cfg)

        rmap = RegisterMap()
        rmap.read_file(str(REPO_ROOT / 'examples' / 'regmap_yaml' / 'regs.yaml'))

        out_py = tmp_path / 'regs.py'
        generators.Python(rmap, str(out_py)).generate()

        expected_bytes = (REPO_ROOT / 'examples' / 'regmap_yaml' / 'sw' / 'regs.py').read_bytes()
        assert out_py.read_bytes() == expected_bytes
        assert 'class _RamRegion' not in out_py.read_text()

        # Smoke-check dynamic import of baseline output
        mod = _import_generated_py(out_py, 'gen_reg_only_baseline')
        bus = _MockBus({0x0040: 0xcafe1234})
        dut = mod.RegMap(bus)
        assert dut.id == 0xcafe1234
        dut.ctrl_bf.baud = 0x2
        assert bus.mem[0x0010] == 0x2

    @pytest.mark.parametrize('bad_width', [8, 16, 64])
    def test_validate_requires_data_width_32_for_rams(self, bad_width, tmp_path):
        """Python.validate() and generate() raise ValueError if has_rams and data_width != 32."""
        rmap = _make_mixed_rmap()
        cfg = config.default_globcfg()
        cfg['data_width'] = bad_width
        config.set_globcfg(cfg)

        gen = generators.Python(rmap, str(tmp_path / 'bad_width.py'))
        with pytest.raises(ValueError, match=r"data_width.*32"):
            gen.validate()
        with pytest.raises(ValueError, match=r"data_width.*32"):
            gen.generate()

    def test_register_only_allows_non_32_data_width(self, tmp_path):
        """Register-only Python generation still supports non-32-bit data_width."""
        cfg = config.default_globcfg()
        cfg['data_width'] = 64
        config.set_globcfg(cfg)

        rmap = RegisterMap()
        rmap.add_registers(
            Register('WIDE_REG', '64-bit register', 0x0).add_bitfields(
                BitField('DATA', 'Data', reset=0, width=64, lsb=0, access='rw', hardware='o')
            )
        )
        out_py = tmp_path / 'wide.py'
        generators.Python(rmap, str(out_py)).generate()
        mod = _import_generated_py(out_py, 'gen_wide_reg_only')
        assert mod.RegMap.WIDE_REG_ADDR == 0x0000

    def test_mixed_interleaved_constants_properties_and_coexistence(self, tmp_path):
        """Mixed CSR+RAM map emits single _RamRegion, constants, cached properties, and working CSRs."""
        rmap = _make_mixed_rmap()
        out_py = tmp_path / 'mixed_regs.py'
        generators.Python(rmap, str(out_py)).generate()
        source = out_py.read_text()

        # Reusable _RamRegion emitted exactly once even with multiple RAMs
        assert source.count('class _RamRegion:') == 1

        mod = _import_generated_py(out_py, 'gen_mixed_regs')
        RegMap = mod.RegMap

        # Constants on RegMap class
        assert RegMap.CTRL_ADDR == 0x0000
        assert RegMap.STATUS_ADDR == 0x2000
        assert RegMap.SAMPLE_RAM_ADDR == 0x1000
        assert RegMap.SAMPLE_RAM_DEPTH == 1024
        assert RegMap.SAMPLE_RAM_SIZE == 4096
        assert RegMap.SAMPLE_RAM_END_ADDR == 0x1fff
        assert RegMap.CONFIG_RAM_ADDR == 0x3000
        assert RegMap.CONFIG_RAM_DEPTH == 256
        assert RegMap.CONFIG_RAM_SIZE == 1024
        assert RegMap.CONFIG_RAM_END_ADDR == 0x33ff

        bus1 = _MockBus({RegMap.STATUS_ADDR: 0x1})
        bus2 = _MockBus()
        dut1 = RegMap(bus1)
        dut2 = RegMap(bus2)

        # Cached property per RegMap instance, distinct across instances, read-only
        assert dut1.sample_ram is dut1.sample_ram
        assert dut1.config_ram is dut1.config_ram
        assert dut1.sample_ram is not dut2.sample_ram
        assert dut1.sample_ram is not dut1.config_ram
        with pytest.raises(AttributeError):
            dut1.sample_ram = None

        # Metadata properties and __len__/__repr__
        sram = dut1.sample_ram
        assert sram.name == 'SAMPLE_RAM'
        assert sram.base_addr == 0x1000
        assert sram.depth == 1024
        assert sram.word_bytes == 4
        assert sram.size == 4096
        assert sram.end_addr == 0x1fff
        assert len(sram) == 1024
        assert 'SAMPLE_RAM' in repr(sram)

        cram = dut1.config_ram
        assert cram.name == 'CONFIG_RAM'
        assert cram.base_addr == 0x3000
        assert cram.depth == 256
        assert cram.word_bytes == 4
        assert cram.size == 1024
        assert cram.end_addr == 0x33ff
        assert len(cram) == 256

        # CSR and RAM coexistence on the same bus
        dut1.ctrl_bf.enable = 1
        dut1.ctrl_bf.mode = 2
        assert dut1.ctrl == 0x21
        assert dut1.ctrl_bf.enable == 1
        assert dut1.ctrl_bf.mode == 2
        assert dut1.status_bf.ready == 1

        dut1.sample_ram.write(0, 0x11223344)
        dut1.config_ram.write(0, 0x55667788)
        assert dut1.sample_ram.read(0) == 0x11223344
        assert dut1.config_ram.read(0) == 0x55667788
        assert dut1.ctrl == 0x21

        # Rebinding _if redirects subsequent RAM accesses
        bus3 = _MockBus({0x1000: 0xaabbccdd})
        dut1._if = bus3
        assert dut1.sample_ram.read(0) == 0xaabbccdd

    def test_read_write_address_calculation_and_masking(self, tmp_path):
        """Verify base + 4*idx byte addressing and unsigned 32-bit read masking."""
        rmap = RegisterMap()
        rmap.add_rams([
            Ram('TINY_RAM', 'Single-word RAM', 0x0000, 1),
            Ram('ODD_RAM', 'Unaligned base non-pow2 RAM', 0x0004, 300),
        ])
        out_py = tmp_path / 'addr_calc.py'
        generators.Python(rmap, str(out_py)).generate()
        mod = _import_generated_py(out_py, 'gen_addr_calc')

        bus = _MockBus()
        dut = mod.RegMap(bus)

        # depth=1 RAM
        dut.tiny_ram.write(0, 0xffffffff)
        assert bus.log[-1] == ('w', 0x0000, 0xffffffff)
        assert dut.tiny_ram.read(0) == 0xffffffff
        assert bus.log[-1] == ('r', 0x0000, 0xffffffff)

        # Non-size-aligned base + first/mid/last word of depth=300 RAM
        test_points = [
            (0, 0x0004, 0x00000000),
            (1, 0x0008, 0x12345678),
            (150, 0x0004 + 4 * 150, 0xdeadbeef),
            (299, 0x0004 + 4 * 299, 0xffffffff),
        ]
        for idx, expected_addr, val in test_points:
            dut.odd_ram.write(idx, val)
            assert bus.log[-1] == ('w', expected_addr, val)
            assert dut.odd_ram.read(idx) == val
            assert bus.log[-1] == ('r', expected_addr, val)

        # Unsigned 32-bit read masking if backend returns signed or >32-bit values
        bus.mem[0x0004] = -1
        assert dut.odd_ram.read(0) == 0xffffffff
        bus.mem[0x0008] = 0x3_dead_beef
        assert dut.odd_ram.read(1) == 0xdeadbeef
        assert dut.odd_ram[0:2] == [0xffffffff, 0xdeadbeef]
        assert dut.odd_ram.read_block(0, 2) == [0xffffffff, 0xdeadbeef]

    def test_read_block_and_write_block(self, tmp_path):
        """Verify block read/write address sequence, empty blocks, iterables, and atomic validation."""
        rmap = RegisterMap()
        rmap.add_rams(Ram('BUF', 'Block test buffer', 0x0200, 8))
        out_py = tmp_path / 'block_ops.py'
        generators.Python(rmap, str(out_py)).generate()
        mod = _import_generated_py(out_py, 'gen_block_ops')

        bus = _MockBus()
        dut = mod.RegMap(bus)
        ram = dut.buf

        # Empty block operations issue zero bus transactions
        assert ram.read_block(0, 0) == []
        assert ram.read_block(8, 0) == []
        ram.write_block(0, [])
        ram.write_block(8, ())
        assert bus.log == []

        # Write with list, tuple, and generator
        ram.write_block(0, [0x10, 0x20, 0x30])
        assert bus.log == [
            ('w', 0x0200, 0x10),
            ('w', 0x0204, 0x20),
            ('w', 0x0208, 0x30),
        ]
        bus.log.clear()

        ram.write_block(3, (0x40, 0x50))
        ram.write_block(5, (0x60 + i * 0x10 for i in range(3)))
        assert ram.read_block(0, 8) == [0x10, 0x20, 0x30, 0x40, 0x50, 0x60, 0x70, 0x80]
        assert ram.read_block(2, 4) == [0x30, 0x40, 0x50, 0x60]

        # Atomic validation: invalid element aborts before ANY write occurs
        bus.log.clear()
        with pytest.raises(ValueError):
            ram.write_block(0, [0xaa, 0xbb, 0x1_0000_0000])
        with pytest.raises(ValueError):
            ram.write_block(0, [0xaa, -1])
        with pytest.raises(TypeError):
            ram.write_block(0, [0xaa, True])
        assert bus.log == []
        assert ram.read_block(0, 3) == [0x10, 0x20, 0x30]

    def test_indexing_and_slicing(self, tmp_path):
        """Verify __getitem__ and __setitem__ for ints, forward/stepped/reverse slices, and depth=1."""
        rmap = RegisterMap()
        rmap.add_rams([
            Ram('ONE', 'Single word', 0x0000, 1),
            Ram('BUF', '8-word buffer', 0x0100, 8),
        ])
        out_py = tmp_path / 'slice_ops.py'
        generators.Python(rmap, str(out_py)).generate()
        mod = _import_generated_py(out_py, 'gen_slice_ops')

        bus = _MockBus()
        dut = mod.RegMap(bus)
        ram = dut.buf

        # Integer indexing
        for i in range(8):
            ram[i] = 0xa000 + i
        assert [ram[i] for i in range(8)] == [0xa000 + i for i in range(8)]
        assert bus.mem[0x0100 + 4 * 5] == 0xa005

        # Forward, open-ended, stepped, empty, and reverse slice reads
        assert ram[:] == [0xa000 + i for i in range(8)]
        assert ram[2:6] == [0xa002, 0xa003, 0xa004, 0xa005]
        assert ram[:3] == [0xa000, 0xa001, 0xa002]
        assert ram[5:] == [0xa005, 0xa006, 0xa007]
        assert ram[0:8:2] == [0xa000, 0xa002, 0xa004, 0xa006]
        assert ram[4:4] == []
        assert ram[6:2] == []
        assert ram[8:8] == []
        assert ram[::-1] == [0xa007 - i for i in range(8)]
        assert ram[5:1:-1] == [0xa005, 0xa004, 0xa003, 0xa002]
        assert ram[3::-1] == [0xa003, 0xa002, 0xa001, 0xa000]

        # Slice writes (contiguous, stepped, reverse, empty, generator)
        ram[1:4] = [0x11, 0x22, 0x33]
        assert ram[0:5] == [0xa000, 0x11, 0x22, 0x33, 0xa004]

        ram[0:8:2] = (1, 2, 3, 4)
        assert ram[:] == [1, 0x11, 2, 0x33, 3, 0xa005, 4, 0xa007]

        ram[5:1:-1] = [50, 40, 30, 20]
        assert ram[2:6] == [20, 30, 40, 50]

        ram[0:3] = (0xf0 + i for i in range(3))
        assert ram[0:3] == [0xf0, 0xf1, 0xf2]

        bus.log.clear()
        ram[4:4] = []
        assert bus.log == []

        # Atomic slice write validation: bad element prevents any writes
        bus.log.clear()
        with pytest.raises(ValueError):
            ram[0:3] = [0x1, 0x2, -5]
        assert bus.log == []
        assert ram[0:3] == [0xf0, 0xf1, 0xf2]

        # depth=1 indexing and slicing
        one = dut.one
        one[0] = 0x12345678
        assert one[0] == 0x12345678
        assert one[:] == [0x12345678]
        assert one[0:1] == [0x12345678]
        assert one[::-1] == [0x12345678]
        one[:] = [0x87654321]
        assert one.read(0) == 0x87654321

    def test_strict_bounds_type_and_value_errors(self, tmp_path):
        """Verify strict IndexError, TypeError, and ValueError enforcement with zero side effects."""
        rmap = RegisterMap()
        rmap.add_rams(Ram('MEM', 'Error-checking buffer', 0x0400, 4))
        out_py = tmp_path / 'err_ops.py'
        generators.Python(rmap, str(out_py)).generate()
        mod = _import_generated_py(out_py, 'gen_err_ops')

        bus = _MockBus()
        dut = mod.RegMap(bus)
        ram = dut.mem

        # --- IndexError: out-of-bounds single, block, and slice accesses ---
        for bad_idx in (-1, -100, 4, 5, 1000):
            with pytest.raises(IndexError):
                ram.read(bad_idx)
            with pytest.raises(IndexError):
                ram.write(bad_idx, 0)
            with pytest.raises(IndexError):
                _ = ram[bad_idx]
            with pytest.raises(IndexError):
                ram[bad_idx] = 0

        for start, count in ((-1, 1), (-1, 0), (4, 1), (5, 0), (3, 2), (0, 5)):
            with pytest.raises(IndexError):
                ram.read_block(start, count)
            with pytest.raises(IndexError):
                ram.write_block(start, [0] * count)

        for bad_slice in (
            slice(-1, 2),
            slice(0, -1),
            slice(0, 5),
            slice(5, None),
            slice(4, 0, -1),
            slice(2, -1, -1),
        ):
            with pytest.raises(IndexError):
                _ = ram[bad_slice]
            with pytest.raises(IndexError):
                ram[bad_slice] = []

        # --- TypeError: bool and non-int indices/counts/values/iterables ---
        for bad_idx in (True, False, 1.5, '0', None):
            with pytest.raises(TypeError):
                ram.read(bad_idx)
            with pytest.raises(TypeError):
                ram.write(bad_idx, 0)
            with pytest.raises(TypeError):
                _ = ram[bad_idx]
            with pytest.raises(TypeError):
                ram[bad_idx] = 0
            with pytest.raises(TypeError):
                ram.read_block(bad_idx, 1)
            with pytest.raises(TypeError):
                ram.read_block(0, bad_idx)
            with pytest.raises(TypeError):
                ram.write_block(bad_idx, [0])

        for bad_slice in (slice(True, 2), slice(0, False), slice(0, 2, True), slice(0, '2')):
            with pytest.raises(TypeError):
                _ = ram[bad_slice]
            with pytest.raises(TypeError):
                ram[bad_slice] = [0]

        for bad_val in (True, False, 1.5, '1', None, [0]):
            with pytest.raises(TypeError):
                ram.write(0, bad_val)
            with pytest.raises(TypeError):
                ram[0] = bad_val
            with pytest.raises(TypeError):
                ram.write_block(0, [bad_val])
            with pytest.raises(TypeError):
                ram[0:1] = [bad_val]

        for bad_iter in (123, None, 'ab', b'ab', bytearray(b'ab')):
            with pytest.raises(TypeError):
                ram.write_block(0, bad_iter)
            with pytest.raises(TypeError):
                ram[0:2] = bad_iter

        # --- ValueError: unsigned 32-bit range, negative count, step=0, slice length mismatch ---
        for bad_val in (-1, -0x80000000, 0x1_0000_0000, 1 << 64):
            with pytest.raises(ValueError):
                ram.write(0, bad_val)
            with pytest.raises(ValueError):
                ram[0] = bad_val
            with pytest.raises(ValueError):
                ram.write_block(0, [bad_val])
            with pytest.raises(ValueError):
                ram[0:1] = [bad_val]

        with pytest.raises(ValueError):
            ram.read_block(0, -1)
        with pytest.raises(ValueError):
            _ = ram[0:2:0]
        with pytest.raises(ValueError):
            ram[0:2:0] = []
        with pytest.raises(ValueError):
            ram[0:3] = [1, 2]
        with pytest.raises(ValueError):
            ram[0:2] = [1, 2, 3]

        # None of the error cases above should have issued a single bus transaction
        assert bus.log == []

    def test_ram_only_yaml_to_python_end_to_end(self, tmp_path):
        """RAM-only YAML (with special docstring chars and 32-bit addresses) generates importable Python."""
        cfg = config.default_globcfg()
        cfg['address_width'] = 32
        config.set_globcfg(cfg)

        yaml_path = tmp_path / 'ram_only.yaml'
        yaml_path.write_text(
            "regmap:\n"
            "  - name: SCRATCH_RAM\n"
            "    type: ram\n"
            "    description: 'Scratch \"buffer\" \\\\ line1\\nline2'\n"
            "    address: 0x00000000\n"
            "    depth: 1\n"
            "  - name: DATA_RAM\n"
            "    type: ram\n"
            "    description: Shared data memory\n"
            "    address: 0x00000004\n"
            "    depth: 300\n"
        )
        rmap = RegisterMap()
        rmap.read_file(str(yaml_path))

        out_py = tmp_path / 'ram_only.py'
        generators.Python(rmap, str(out_py)).generate()
        source = out_py.read_text()
        assert 'class _Reg' not in source
        assert source.count('class _RamRegion:') == 1
        assert 'SCRATCH_RAM_ADDR = 0x00000000' in source
        assert 'DATA_RAM_ADDR = 0x00000004' in source
        assert 'DATA_RAM_END_ADDR = 0x000004b3' in source

        mod = _import_generated_py(out_py, 'gen_ram_only_yaml')
        bus = _MockBus()
        dut = mod.RegMap(bus)
        dut.scratch_ram[0] = 0xfeedface
        dut.data_ram[299] = 0x01020304
        assert dut.scratch_ram[0] == 0xfeedface
        assert dut.data_ram[299] == 0x01020304
        assert bus.mem == {0x00000000: 0xfeedface, 0x000004b0: 0x01020304}
