#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Generator tests for RAM-enabled register maps (Markdown, Python, VHDL)."""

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
