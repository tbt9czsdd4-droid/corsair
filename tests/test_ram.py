#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Unit tests for the RAM data model, unified RegisterMap validation, YAML/JSON I/O, and Generator guards."""

import copy
import json
import pytest
import yaml
import corsair
from corsair import BitField, Ram, Register, RegisterMap, config, generators, utils


@pytest.fixture(autouse=True)
def reset_globcfg():
    """Ensure every test starts and finishes with default global configuration."""
    config.set_globcfg(config.default_globcfg())
    yield
    config.set_globcfg(config.default_globcfg())


# ---------------------------------------------------------------------------
# Ram model & Register compatibility properties
# ---------------------------------------------------------------------------

class TestRamModel:
    """Tests for corsair.Ram properties, setters, equality, and validation."""

    def test_exported_at_top_level(self):
        assert hasattr(corsair, 'Ram')
        assert corsair.Ram is Ram

    def test_register_entry_type_and_size(self):
        reg = Register('CTRL', 'Control register', 0x0)
        assert reg.entry_type == 'register'
        assert reg.size == 4
        # Register.as_dict() must remain unchanged (no type/size keys added)
        d = reg.as_dict()
        assert set(d.keys()) == {'name', 'description', 'address', 'bitfields'}

        cfg = config.default_globcfg()
        cfg['data_width'] = 64
        config.set_globcfg(cfg)
        assert reg.size == 8

    @pytest.mark.parametrize('address,depth,exp_size,exp_last_word,exp_end,exp_addr_w', [
        (0x0000, 1, 4, 0x0000, 0x0003, 1),
        (0x0004, 2, 8, 0x0008, 0x000b, 1),
        (0x0010, 3, 12, 0x0018, 0x001b, 2),
        (0x0100, 4, 16, 0x010c, 0x010f, 2),
        (0x0100, 5, 20, 0x0110, 0x0113, 3),
        (0x1000, 256, 1024, 0x13fc, 0x13ff, 8),
        (0x1000, 300, 1200, 0x14ac, 0x14af, 9),
        (0x1000, 1024, 4096, 0x1ffc, 0x1fff, 10),
        (0x2000, 1025, 4100, 0x3000, 0x3003, 11),
    ])
    def test_derived_properties(self, address, depth, exp_size, exp_last_word, exp_end, exp_addr_w):
        ram = Ram('SAMPLE_RAM', 'Sample buffer', address, depth)
        assert ram.name == 'SAMPLE_RAM'
        assert ram.description == 'Sample buffer'
        assert ram.address == address
        assert ram.depth == depth
        assert ram.entry_type == 'ram'
        assert ram.width == 32
        assert ram.word_bytes == 4
        assert ram.access == 'rw'
        assert ram.size == exp_size
        assert ram.last_word_address == exp_last_word
        assert ram.end_address == exp_end
        assert ram.addr_width == exp_addr_w
        ram.validate()

    def test_derived_properties_when_none(self):
        ram = Ram('UNSET_RAM')
        assert ram.address is None
        assert ram.depth is None
        assert ram.size is None
        assert ram.last_word_address is None
        assert ram.end_address is None
        assert ram.addr_width is None
        assert 'UNSET_RAM' in str(ram)
        assert 'UNSET_RAM' in repr(ram)

        ram.depth = 16
        assert ram.size == 64
        assert ram.addr_width == 4
        assert ram.last_word_address is None
        assert ram.end_address is None

    def test_str_conversions_and_force_name_case(self):
        ram = Ram('sample_ram', 'Desc', '0x1000', '0x100')
        assert ram.address == 0x1000
        assert ram.depth == 256
        assert ram.name == 'sample_ram'

        cfg = config.default_globcfg()
        cfg['force_name_case'] = 'upper'
        config.set_globcfg(cfg)
        assert ram.name == 'SAMPLE_RAM'

        cfg['force_name_case'] = 'lower'
        config.set_globcfg(cfg)
        assert ram.name == 'sample_ram'

    def test_as_dict_and_etc(self):
        ram = Ram('CONFIG_RAM', 'Config memory', 0x3000, 256, custom_tag='foo')
        assert ram.etc == {'custom_tag': 'foo'}
        assert ram.as_dict() == {
            'name': 'CONFIG_RAM',
            'type': 'ram',
            'description': 'Config memory',
            'address': 0x3000,
            'depth': 256,
            'custom_tag': 'foo',
        }

    def test_equality(self):
        ram1 = Ram('MEM', 'Shared RAM', 0x1000, 64)
        ram2 = copy.deepcopy(ram1)
        assert ram1 == ram2
        assert not (ram1 != ram2)

        ram2.depth = 128
        assert ram1 != ram2
        assert not (ram1 == ram2)

        reg = Register('MEM', 'Shared RAM', 0x1000)
        assert (ram1 == reg) is False
        assert (ram1 != reg) is True
        assert (reg == ram1) is False
        assert (reg != ram1) is True

        with pytest.raises(TypeError):
            _ = ram1 == 42
        with pytest.raises(TypeError):
            _ = ram1 != 42

    def test_width_and_bitfields_kwargs(self):
        ram = Ram('MEM', 'desc', 0x0, 16, width=32)
        assert ram.width == 32
        assert 'width' not in ram.etc

        ram_str = Ram('MEM2', 'desc', 0x0, 16, width='32')
        assert ram_str.width == 32

        for bad_width in (16, 64, 8, 0, True, False, 'abc'):
            with pytest.raises(ValueError):
                Ram('MEM', 'desc', 0x0, 16, width=bad_width)

        with pytest.raises(ValueError):
            Ram('MEM', 'desc', 0x0, 16, bitfields=[])

    @pytest.mark.parametrize('bad_depth', [0, -1, -256, '0', '-4', True, False, 'abc', 1.5])
    def test_invalid_depths_rejected(self, bad_depth):
        with pytest.raises(ValueError):
            Ram('MEM', 'desc', 0x0, bad_depth)

    def test_none_depth_fails_validate(self):
        ram = Ram('MEM', 'desc', 0x0, None)
        with pytest.raises(AssertionError):
            ram.validate()

    def test_invalid_setters(self):
        with pytest.raises(ValueError):
            Ram(name=123, address=0, depth=4)
        with pytest.raises(ValueError):
            Ram(name='MEM', description=123, address=0, depth=4)
        with pytest.raises(ValueError):
            Ram(name='MEM', address=True, depth=4)
        with pytest.raises(ValueError):
            Ram(name='MEM', address=False, depth=4)
        with pytest.raises(ValueError):
            Ram(name='MEM', address='not_an_int', depth=4)

        ram_neg = Ram('MEM', 'desc', -4, 4)
        with pytest.raises(AssertionError):
            ram_neg.validate()

        ram_unaligned = Ram('MEM', 'desc', 0x2, 4)
        with pytest.raises(AssertionError):
            ram_unaligned.validate()

    @pytest.mark.parametrize('bad_name', [
        '', '1RAM', '_RAM', 'RAM_', 'MY__RAM', 'RAM-1', 'RAM 1',
        # Python keywords (exact and uppercase)
        'class', 'CLASS', 'def', 'DEF', 'return', 'RETURN', 'import', 'from',
        'if', 'IF', 'None', 'True', 'False', 'lambda', 'pass', 'with',
        # VHDL reserved words
        'signal', 'SIGNAL', 'buffer', 'BUFFER', 'register', 'REGISTER',
        'entity', 'port', 'bus', 'map', 'range', 'type', 'end', 'file',
        'block', 'in', 'out', 'process', 'component',
    ])
    def test_invalid_ram_identifiers(self, bad_name):
        ram = Ram(bad_name, 'desc', 0x0, 4)
        with pytest.raises(AssertionError):
            ram.validate()


# ---------------------------------------------------------------------------
# RegisterMap collections, ordering, lookup, and compatibility
# ---------------------------------------------------------------------------

class TestRegisterMapRamCollections:
    """Tests for RegisterMap._rams, entries, lookup, and register-only compatibility."""

    def test_register_only_backward_compatibility(self):
        rmap = RegisterMap()
        assert rmap.has_rams is False
        assert rmap.rams == []
        assert rmap.ram_names == []
        assert rmap.entries == []
        assert rmap.entry_names == []

        r0 = Register('CTRL', 'Control', 0x0)
        r1 = Register('STATUS', 'Status', 0x4)
        rmap.add_registers([r0, r1])
        assert rmap.has_rams is False
        assert len(rmap) == 2
        assert list(rmap) == [r0, r1]
        assert rmap.entries == [r0, r1]
        assert rmap.entry_names == ['CTRL', 'STATUS']

    def test_mixed_interleaved_ordering_and_lookup(self):
        ctrl = Register('CTRL', 'Control', 0x0000).add_bitfields(
            BitField('ENABLE', 'Enable', lsb=0, width=1, access='rw', hardware='o'))
        sample_ram = Ram('SAMPLE_RAM', 'Samples', 0x1000, 1024)
        status = Register('STATUS', 'Status', 0x2000).add_bitfields(
            BitField('READY', 'Ready', lsb=0, width=1, access='ro', hardware='i'))
        config_ram = Ram('CONFIG_RAM', 'Config', 0x3000, 256)

        rmap = RegisterMap()
        # Add out of address order to verify sorting
        rmap.add_rams(config_ram)
        rmap.add_registers(status)
        rmap.add_rams(sample_ram)
        rmap.add_registers(ctrl)

        assert rmap.has_rams is True
        # Register-only APIs stay register-only
        assert len(rmap) == 2
        assert list(rmap) == [ctrl, status]
        assert rmap.regs == [ctrl, status]
        assert rmap.reg_names == ['CTRL', 'STATUS']
        assert rmap[0] == ctrl
        assert rmap[1] == status
        with pytest.raises(KeyError):
            _ = rmap[2]

        # RAM APIs
        assert rmap.rams == [sample_ram, config_ram]
        assert rmap.ram_names == ['SAMPLE_RAM', 'CONFIG_RAM']

        # Unified entries API
        assert rmap.entries == [ctrl, sample_ram, status, config_ram]
        assert rmap.entry_names == ['CTRL', 'SAMPLE_RAM', 'STATUS', 'CONFIG_RAM']
        assert sample_ram in rmap.entries
        assert ctrl in rmap.entries

        # Name lookup works for both registers and RAMs
        assert rmap['CTRL'] == ctrl
        assert rmap['STATUS'] == status
        assert rmap['SAMPLE_RAM'] == sample_ram
        assert rmap['CONFIG_RAM'] == config_ram
        with pytest.raises(KeyError):
            _ = rmap['NONEXISTENT']

        # String representation and equality
        text = str(rmap)
        assert 'SAMPLE_RAM' in text
        assert 'CONFIG_RAM' in text
        assert 'CTRL' in text
        assert 'STATUS' in text

        rmap_copy = copy.deepcopy(rmap)
        assert rmap == rmap_copy
        rmap_copy['CONFIG_RAM'].depth = 128
        assert rmap != rmap_copy

        rmap.validate()

    def test_add_rams_type_and_depth_guards(self):
        rmap = RegisterMap()
        with pytest.raises(AssertionError):
            rmap.add_rams(Register('R0', 'Not a ram', 0x0))
        with pytest.raises(AssertionError):
            rmap.add_registers(Ram('M0', 'Not a reg', 0x0, 4))
        with pytest.raises(AssertionError):
            rmap.add_rams(Ram('M0', 'Missing depth', 0x0, None))


# ---------------------------------------------------------------------------
# Alignment, Overlaps, Auto-increment, Bounds, and Identifier Collisions
# ---------------------------------------------------------------------------

class TestUnifiedValidation:
    """Tests for alignment, overlaps, auto-increment, bounds, and identifier collisions."""

    def test_ram_alignment_rules(self):
        # Even with address_alignment='none', RAMs must be 4-byte aligned
        cfg = config.default_globcfg()
        cfg['address_alignment'] = 'none'
        config.set_globcfg(cfg)

        rmap = RegisterMap()
        with pytest.raises(AssertionError):
            rmap.add_rams(Ram('BAD_RAM', 'Unaligned', 0x2, 16))
        # 4-byte aligned non-size-aligned base is valid!
        rmap.add_rams(Ram('GOOD_RAM', 'Unaligned-to-size but 4B aligned', 0x4, 1024))
        rmap.validate()

        # Stricter alignment (> 4) must also be respected by RAMs
        cfg['address_alignment'] = 128
        config.set_globcfg(cfg)
        rmap2 = RegisterMap()
        with pytest.raises(AssertionError):
            rmap2.add_rams(Ram('BAD_128', 'Not 128B aligned', 0x4, 16))
        rmap2.add_rams(Ram('GOOD_128', '128B aligned', 0x80, 16))
        rmap2.validate()

        # Post-add mutation to unaligned address caught by validate()
        rmap2['GOOD_128'].address = 0x84
        with pytest.raises(AssertionError):
            rmap2.validate()

    def test_ram_ram_overlaps_and_adjacency(self):
        rmap = RegisterMap()
        # Base RAM: 0x1000 .. 0x100f (depth=4, 16 bytes)
        rmap.add_rams(Ram('RAM_A', 'Main', 0x1000, 4))

        # Exact same base
        with pytest.raises(AssertionError):
            rmap.add_rams(Ram('OVERLAP_SAME', '', 0x1000, 4))
        # Starts inside RAM_A
        with pytest.raises(AssertionError):
            rmap.add_rams(Ram('OVERLAP_TAIL', '', 0x100c, 4))
        # Ends inside RAM_A
        with pytest.raises(AssertionError):
            rmap.add_rams(Ram('OVERLAP_HEAD', '', 0x0ff4, 4))
        # Contained inside RAM_A
        with pytest.raises(AssertionError):
            rmap.add_rams(Ram('OVERLAP_INNER', '', 0x1004, 2))
        # Encloses RAM_A
        with pytest.raises(AssertionError):
            rmap.add_rams(Ram('OVERLAP_OUTER', '', 0x0ff0, 16))

        # Adjacent before (0x0ff0..0x0fff) and after (0x1010..0x101f) are valid
        rmap.add_rams([
            Ram('RAM_BEFORE', 'Adjacent before', 0x0ff0, 4),
            Ram('RAM_AFTER', 'Adjacent after', 0x1010, 4),
        ])
        rmap.validate()

        # Post-add mutation creating overlap is caught by validate()
        rmap['RAM_BEFORE'].depth = 5  # now 0x0ff0..0x1003 overlaps RAM_A
        with pytest.raises(AssertionError):
            rmap.validate()

    def test_reg_ram_overlaps_and_adjacency(self):
        # RAM first, then Register
        rmap = RegisterMap()
        rmap.add_rams(Ram('MEM', 'Buffer', 0x1000, 4))  # 0x1000..0x100f

        for bad_addr in (0x1000, 0x1004, 0x1008, 0x100c):
            with pytest.raises(AssertionError):
                rmap.add_registers(Register('BAD_REG', '', bad_addr))

        # Adjacent registers before (0x0ffc) and after (0x1010) are valid
        rmap.add_registers([
            Register('REG_BEFORE', '', 0x0ffc),
            Register('REG_AFTER', '', 0x1010),
        ])
        rmap.validate()

        # Register first, then RAM
        rmap2 = RegisterMap()
        rmap2.add_registers(Register('CTRL', '', 0x1008))
        with pytest.raises(AssertionError):
            rmap2.add_rams(Ram('MEM_OVERLAP', '', 0x1000, 4))

        # Unaligned register (address_alignment='none') straddling RAM boundary
        cfg = config.default_globcfg()
        cfg['address_alignment'] = 'none'
        config.set_globcfg(cfg)
        rmap3 = RegisterMap()
        rmap3.add_rams(Ram('MEM', '', 0x1000, 4))  # 0x1000..0x100f
        with pytest.raises(AssertionError):
            rmap3.add_registers(Register('STRADDLE_START', '', 0x0ffe))  # 0x0ffe..0x1001
        with pytest.raises(AssertionError):
            rmap3.add_registers(Register('STRADDLE_END', '', 0x100e))  # 0x100e..0x1011

        # Post-add mutation of Register address into RAM caught by validate()
        rmap3.add_registers(Register('MOVING_REG', '', 0x0ffc))
        rmap3.validate()
        rmap3['MOVING_REG'].address = 0x1004
        with pytest.raises(AssertionError):
            rmap3.validate()

    def test_auto_increment_after_ram_and_register(self):
        # First entry with no address fails
        rmap_empty = RegisterMap()
        with pytest.raises(AssertionError):
            rmap_empty.add_rams(Ram('FIRST_RAM', '', None, 4))

        # Auto-increment disabled fails
        rmap_no_incr = RegisterMap()
        rmap_no_incr.add_registers(Register('R0', '', 0x0))
        with pytest.raises(AssertionError):
            rmap_no_incr.add_rams(Ram('RAM_NO_INCR', '', None, 4))

        # Default data_width increment (4) + data_width alignment (4)
        cfg = config.default_globcfg()
        cfg['address_increment'] = 'data_width'
        cfg['address_alignment'] = 'data_width'
        config.set_globcfg(cfg)

        rmap = RegisterMap()
        rmap.add_registers(Register('CTRL', '', 0x0))
        rmap.add_rams(Ram('RAM_NONPOW2', '', None, 300))  # 0x4 .. 0x4b3 (size=1200=0x4b0)
        assert rmap['RAM_NONPOW2'].address == 0x4
        rmap.add_registers(Register('STATUS', '', None))  # 0x4 + 0x4b0 = 0x4b4
        assert rmap['STATUS'].address == 0x4b4
        rmap.add_rams(Ram('RAM_ONE', '', None, 1))  # 0x4b8 .. 0x4bb
        assert rmap['RAM_ONE'].address == 0x4b8
        rmap.add_rams(Ram('RAM_NEXT', '', None, 4))  # 0x4bc .. 0x4cb
        assert rmap['RAM_NEXT'].address == 0x4bc
        rmap.validate()

    def test_auto_increment_after_ram_rounding(self):
        # addr_step > 4 rounds up
        cfg = config.default_globcfg()
        cfg['address_increment'] = 0x100
        cfg['address_alignment'] = 'data_width'
        config.set_globcfg(cfg)

        rmap = RegisterMap()
        rmap.add_rams(Ram('MEM', '', 0x1000, 300))  # ends at 0x14af, next raw = 0x14b0
        rmap.add_registers(Register('AFTER_STEP', '', None))
        assert rmap['AFTER_STEP'].address == 0x1500
        rmap.validate()

        # align_val > 4 rounds up
        cfg = config.default_globcfg()
        cfg['address_increment'] = 'data_width'
        cfg['address_alignment'] = 0x100
        config.set_globcfg(cfg)

        rmap2 = RegisterMap()
        rmap2.add_rams(Ram('MEM', '', 0x1000, 300))  # next raw = 0x14b0
        rmap2.add_rams(Ram('MEM2', '', None, 4))
        assert rmap2['MEM2'].address == 0x1500
        rmap2.validate()

        # Both addr_step > 4 and align_val > 4 (LCM of 0x18=24 and 0x10=16 is 0x30=48)
        cfg = config.default_globcfg()
        cfg['address_increment'] = 0x18
        cfg['address_alignment'] = 0x10
        config.set_globcfg(cfg)

        rmap3 = RegisterMap()
        rmap3.add_rams(Ram('MEM', '', 0x1000, 3))  # 0x1000..0x100b, next raw = 0x100c (4108)
        rmap3.add_registers(Register('NEXT_REG', '', None))
        # First multiple of 48 >= 4108 is 4128 (0x1020): 4128 % 24 == 0 and 4128 % 16 == 0
        assert rmap3['NEXT_REG'].address == 0x1020
        assert rmap3['NEXT_REG'].address % 0x18 == 0
        assert rmap3['NEXT_REG'].address % 0x10 == 0
        rmap3.validate()

    def test_address_width_and_data_width_bounds(self):
        # data_width != 32 rejected when RAMs present
        cfg = config.default_globcfg()
        cfg['data_width'] = 64
        config.set_globcfg(cfg)
        rmap = RegisterMap()
        rmap.add_rams(Ram('MEM', '', 0x0, 4))
        with pytest.raises(AssertionError):
            rmap.validate()

        # address_width < 2 rejected
        cfg = config.default_globcfg()
        cfg['address_width'] = 1
        config.set_globcfg(cfg)
        rmap = RegisterMap()
        rmap.add_rams(Ram('MEM', '', 0x0, 1))
        with pytest.raises(AssertionError):
            rmap.validate()

        # address_width == 2 allows depth=1 at 0x0 (end=0x3 < 4), rejects depth=2
        cfg['address_width'] = 2
        config.set_globcfg(cfg)
        rmap = RegisterMap()
        rmap.add_rams(Ram('MEM', '', 0x0, 1))
        rmap.validate()
        rmap['MEM'].depth = 2
        with pytest.raises(AssertionError):
            rmap.validate()

        # address_width == 12 (0x000..0xfff): exact fit vs 1-word overflow
        cfg['address_width'] = 12
        config.set_globcfg(cfg)
        rmap = RegisterMap()
        rmap.add_rams(Ram('FULL_RAM', '', 0x0, 1024))  # 0x000..0xfff
        rmap.validate()

        rmap_ovf = RegisterMap()
        rmap_ovf.add_rams(Ram('OVF_RAM', '', 0x4, 1024))  # 0x004..0x1003
        with pytest.raises(AssertionError):
            rmap_ovf.validate()

        # Register overflow when has_rams is True
        rmap_reg_fit = RegisterMap()
        rmap_reg_fit.add_rams(Ram('SMALL_RAM', '', 0x0, 1))
        rmap_reg_fit.add_registers(Register('TOP_REG', '', 0xffc))  # 0xffc..0xfff
        rmap_reg_fit.validate()

        rmap_reg_ovf = RegisterMap()
        rmap_reg_ovf.add_rams(Ram('SMALL_RAM', '', 0x0, 1))
        rmap_reg_ovf.add_registers(Register('OOB_REG', '', 0x1000))  # 0x1000..0x1003
        with pytest.raises(AssertionError):
            rmap_reg_ovf.validate()

    def test_duplicate_and_case_insensitive_names(self):
        rmap = RegisterMap()
        rmap.add_registers(Register('CTRL', '', 0x0))
        rmap.add_rams(Ram('SAMPLE_RAM', '', 0x1000, 16))

        # Duplicate RAM (exact and different case)
        with pytest.raises(AssertionError):
            rmap.add_rams(Ram('SAMPLE_RAM', '', 0x2000, 16))
        with pytest.raises(AssertionError):
            rmap.add_rams(Ram('sample_ram', '', 0x2000, 16))

        # RAM matching existing Register (exact and different case)
        with pytest.raises(AssertionError):
            rmap.add_rams(Ram('CTRL', '', 0x2000, 16))
        with pytest.raises(AssertionError):
            rmap.add_rams(Ram('ctrl', '', 0x2000, 16))

        # Register matching existing RAM (exact and different case)
        with pytest.raises(AssertionError):
            rmap.add_registers(Register('SAMPLE_RAM', '', 0x2000))
        with pytest.raises(AssertionError):
            rmap.add_registers(Register('Sample_Ram', '', 0x2000))

        # Post-add mutation creating case-insensitive duplicate caught by validate()
        rmap.add_rams(Ram('OTHER_RAM', '', 0x2000, 16))
        rmap['OTHER_RAM'].name = 'ctrl'
        with pytest.raises(AssertionError):
            rmap.validate()

    def test_python_and_vhdl_identifier_collisions(self):
        # Python <reg>_bf property collision with RAM name
        rmap = RegisterMap()
        rmap.add_registers(Register('CTRL', '', 0x0))
        rmap.add_rams(Ram('CTRL_BF', '', 0x1000, 16))
        with pytest.raises(AssertionError):
            rmap.validate()

        # Python <RAM>_END_ADDR constant collision with <RAM>_END entry's _ADDR constant
        rmap2 = RegisterMap()
        rmap2.add_rams(Ram('BUF', '', 0x1000, 16))
        rmap2.add_registers(Register('BUF_END', '', 0x0))
        with pytest.raises(AssertionError):
            rmap2.validate()

        rmap3 = RegisterMap()
        rmap3.add_rams(Ram('BUF', '', 0x1000, 16))
        rmap3.add_rams(Ram('BUF_END', '', 0x2000, 16))
        with pytest.raises(AssertionError):
            rmap3.validate()

        # Register with illegal VHDL/Python identifier in a mixed map
        for bad_reg_name in ('signal', 'class', 'REG_', 'REG__A'):
            rmap_bad = RegisterMap()
            rmap_bad.add_registers(Register(bad_reg_name, '', 0x0))
            rmap_bad.add_rams(Ram('MEM', '', 0x1000, 16))
            with pytest.raises(AssertionError):
                rmap_bad.validate()

        # Cross-register bitfield port / constant collision (csr_a_b_c_out & A_B_C_POS)
        rmap_bf = RegisterMap()
        rmap_bf.add_registers([
            Register('A', '', 0x0).add_bitfields(BitField('B_C', '', lsb=0, width=1, access='rw', hardware='o')),
            Register('A_B', '', 0x4).add_bitfields(BitField('C', '', lsb=0, width=1, access='rw', hardware='o')),
        ])
        rmap_bf.add_rams(Ram('MEM', '', 0x1000, 16))
        with pytest.raises(AssertionError):
            rmap_bf.validate()


# ---------------------------------------------------------------------------
# Generator.supports_rams guard
# ---------------------------------------------------------------------------

class TestGeneratorRamSupport:
    """Tests for explicit ValueError on unsupported generators when RAMs are present."""

    @staticmethod
    def _make_mixed_rmap():
        rmap = RegisterMap()
        rmap.add_registers(Register('CTRL', 'Control', 0x0).add_bitfields(
            BitField('EN', 'Enable', lsb=0, width=1, access='rw', hardware='o')))
        rmap.add_rams(Ram('SAMPLE_RAM', 'Samples', 0x1000, 256))
        return rmap

    @pytest.mark.parametrize('gen_cls', [
        generators.Verilog,
        generators.VerilogHeader,
        generators.CHeader,
        generators.SystemVerilogPackage,
        generators.Txt,
        generators.Asciidoc,
    ])
    def test_unsupported_generators_raise_value_error(self, gen_cls, tmp_path):
        assert gen_cls.supports_rams is False
        rmap = self._make_mixed_rmap()
        gen = gen_cls(rmap, path=str(tmp_path / 'out.tmp'))

        expected_msg = "Generator '%s' does not support RAM regions." % gen_cls.__name__
        with pytest.raises(ValueError, match=expected_msg):
            gen.validate()
        with pytest.raises(ValueError, match=expected_msg):
            gen.generate()

    def test_custom_generator_defaults_to_unsupported(self):
        class CustomGen(generators.Generator):
            pass

        assert CustomGen.supports_rams is False
        gen = CustomGen(self._make_mixed_rmap())
        with pytest.raises(ValueError, match="Generator 'CustomGen' does not support RAM regions."):
            gen.validate()

    @pytest.mark.parametrize('gen_cls', [
        generators.Json,
        generators.Yaml,
        generators.Vhdl,
        generators.Python,
        generators.Markdown,
    ])
    def test_supported_generators_pass_validate(self, gen_cls, tmp_path):
        assert gen_cls.supports_rams is True
        rmap = self._make_mixed_rmap()
        kwargs = {'interface': 'amm'} if gen_cls is generators.Vhdl else {}
        gen = gen_cls(rmap, path=str(tmp_path / 'out.tmp'), **kwargs)
        gen.validate()


# ---------------------------------------------------------------------------
# YAML & JSON Parsing, Serialization, and Round-Trip Tests (Phase 3)
# ---------------------------------------------------------------------------

def _write_format_file(path, payload, fmt):
    if fmt == 'yaml':
        with open(path, 'w') as f:
            yaml.safe_dump(payload, f, sort_keys=False)
    else:
        with open(path, 'w') as f:
            json.dump(payload, f, indent=4)


def _dump_rmap(rmap, path, fmt):
    if fmt == 'yaml':
        generators.Yaml(rmap, str(path)).generate()
    else:
        generators.Json(rmap, str(path)).generate()


class TestYamlJsonRoundTrip:
    """YAML and JSON serialization and round-trip tests for register-only, RAM-only, and mixed maps."""

    @pytest.mark.parametrize('fmt', ['yaml', 'json'])
    def test_register_only_round_trip_and_unchanged_output(self, fmt, tmp_path):
        rmap = utils.create_template()
        rmap[0].etc['the_answer'] = 42

        out1 = tmp_path / ('reg_only_1.' + fmt)
        out2 = tmp_path / ('reg_only_2.' + fmt)

        _dump_rmap(rmap, out1, fmt)

        # Verify serialized register-only schema is unchanged (no 'type' key added)
        raw_text_1 = out1.read_text()
        parsed_raw = yaml.safe_load(raw_text_1) if fmt == 'yaml' else json.loads(raw_text_1)
        assert list(parsed_raw.keys()) == ['regmap']
        assert len(parsed_raw['regmap']) == len(rmap)
        for entry in parsed_raw['regmap']:
            assert 'type' not in entry
            assert 'bitfields' in entry

        # Round-trip: File1 -> rmap1 -> File2 -> rmap2
        rmap1 = RegisterMap()
        rmap1.read_file(str(out1))
        assert rmap1 == rmap
        assert rmap1.has_rams is False
        assert rmap1[0].etc['the_answer'] == 42

        _dump_rmap(rmap1, out2, fmt)
        assert out2.read_text() == raw_text_1

        rmap2 = RegisterMap()
        rmap2.read_file(str(out2))
        assert rmap1 == rmap2

    @pytest.mark.parametrize('fmt', ['yaml', 'json'])
    def test_ram_only_round_trip(self, fmt, tmp_path):
        src_data = {
            'regmap': [
                {
                    'name': 'SMALL_RAM',
                    'type': 'ram',
                    'address': 0x0000,
                    'depth': 1,
                    'width': 32,
                },
                {
                    'name': 'NONPOW2_RAM',
                    'type': 'ram',
                    'description': 'Non-power-of-two buffer',
                    'address': '0x0100',
                    'depth': '300',
                    'width': '32',
                    'custom_meta': 'keep_me',
                },
                {
                    'name': 'MAIN_RAM',
                    'type': 'ram',
                    'description': 'Main sample RAM',
                    'address': 0x1000,
                    'depth': 1024,
                },
            ]
        }
        in_file = tmp_path / ('ram_only_in.' + fmt)
        out_file = tmp_path / ('ram_only_out.' + fmt)
        _write_format_file(in_file, src_data, fmt)

        rmap1 = RegisterMap()
        rmap1.read_file(str(in_file))
        rmap1.validate()

        assert rmap1.has_rams is True
        assert len(rmap1) == 0
        assert rmap1.regs == []
        assert rmap1.ram_names == ['SMALL_RAM', 'NONPOW2_RAM', 'MAIN_RAM']
        assert rmap1['SMALL_RAM'].description == ''
        assert rmap1['SMALL_RAM'].etc == {}
        assert rmap1['NONPOW2_RAM'].address == 0x0100
        assert rmap1['NONPOW2_RAM'].depth == 300
        assert rmap1['NONPOW2_RAM'].etc == {'custom_meta': 'keep_me'}
        assert 'width' not in rmap1['NONPOW2_RAM'].etc
        assert 'type' not in rmap1['NONPOW2_RAM'].etc

        _dump_rmap(rmap1, out_file, fmt)
        parsed = yaml.safe_load(out_file.read_text()) if fmt == 'yaml' else json.loads(out_file.read_text())
        assert [e['name'] for e in parsed['regmap']] == ['SMALL_RAM', 'NONPOW2_RAM', 'MAIN_RAM']
        assert all(e['type'] == 'ram' for e in parsed['regmap'])
        assert parsed['regmap'][1]['custom_meta'] == 'keep_me'

        rmap2 = RegisterMap()
        rmap2.read_file(str(out_file))
        rmap2.validate()
        assert rmap1 == rmap2

    @pytest.mark.parametrize('fmt', ['yaml', 'json'])
    def test_interleaved_multi_ram_round_trip(self, fmt, tmp_path):
        # Schema from PLAN.md Section 5.1
        src_yaml = """\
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
        reset: 0
        width: 2
        lsb: 1
        access: rw
        hardware: o
        enums:
          - name: IDLE
            value: 0
            description: Idle mode
          - name: RUN
            value: 1
            description: Active mode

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

  - name: CONFIG_RAM
    type: ram
    description: Shared configuration memory
    address: 0x3000
    depth: 256
"""
        src_data = yaml.safe_load(src_yaml)
        in_file = tmp_path / ('mixed_in.' + fmt)
        out1_file = tmp_path / ('mixed_out1.' + fmt)
        out2_file = tmp_path / ('mixed_out2.' + fmt)
        _write_format_file(in_file, src_data, fmt)

        rmap1 = RegisterMap()
        rmap1.read_file(str(in_file))
        rmap1.validate()

        assert rmap1.entry_names == ['CTRL', 'SAMPLE_RAM', 'STATUS', 'CONFIG_RAM']
        assert rmap1.reg_names == ['CTRL', 'STATUS']
        assert rmap1.ram_names == ['SAMPLE_RAM', 'CONFIG_RAM']

        _dump_rmap(rmap1, out1_file, fmt)
        parsed = yaml.safe_load(out1_file.read_text()) if fmt == 'yaml' else json.loads(out1_file.read_text())
        assert [e['name'] for e in parsed['regmap']] == ['CTRL', 'SAMPLE_RAM', 'STATUS', 'CONFIG_RAM']
        assert 'type' not in parsed['regmap'][0]
        assert parsed['regmap'][1]['type'] == 'ram'
        assert 'type' not in parsed['regmap'][2]
        assert parsed['regmap'][3]['type'] == 'ram'

        rmap2 = RegisterMap()
        rmap2.read_file(str(out1_file))
        rmap2.validate()
        assert rmap1 == rmap2

        _dump_rmap(rmap2, out2_file, fmt)
        assert out2_file.read_text() == out1_file.read_text()

    def test_cross_format_yaml_json_round_trip(self, tmp_path):
        rmap = RegisterMap()
        rmap.add_registers([
            Register('CTRL', 'Control', 0x0).add_bitfields(
                BitField('EN', 'Enable', lsb=0, width=1, access='rw', hardware='o')),
            Register('STATUS', 'Status', 0x2000).add_bitfields(
                BitField('DONE', 'Done', lsb=0, width=1, access='ro', hardware='i')),
        ])
        rmap.add_rams([
            Ram('BUF_A', 'Buffer A', 0x1000, 300),
            Ram('BUF_B', 'Buffer B', 0x3000, 1),
        ])

        yaml_path = tmp_path / 'map.yaml'
        json_path = tmp_path / 'map.json'
        yaml_path_2 = tmp_path / 'map2.yaml'

        generators.Yaml(rmap, str(yaml_path)).generate()
        rmap_from_yaml = RegisterMap()
        rmap_from_yaml.read_yaml(str(yaml_path))
        assert rmap_from_yaml == rmap

        generators.Json(rmap_from_yaml, str(json_path)).generate()
        rmap_from_json = RegisterMap()
        rmap_from_json.read_json(str(json_path))
        assert rmap_from_json == rmap

        generators.Yaml(rmap_from_json, str(yaml_path_2)).generate()
        assert yaml_path_2.read_text() == yaml_path.read_text()

    @pytest.mark.parametrize('fmt', ['yaml', 'json'])
    def test_out_of_order_input_sorted_and_explicit_register_type_stripped(self, fmt, tmp_path):
        src_data = {
            'regmap': [
                {
                    'name': 'CONFIG_RAM',
                    'type': 'ram',
                    'description': 'Config',
                    'address': 0x3000,
                    'depth': 64,
                },
                {
                    'name': 'STATUS',
                    'type': 'register',
                    'description': 'Status',
                    'address': 0x2000,
                    'bitfields': [
                        {'name': 'RDY', 'description': 'Ready', 'lsb': 0, 'width': 1, 'access': 'ro', 'hardware': 'i'}
                    ],
                },
                {
                    'name': 'SAMPLE_RAM',
                    'type': 'ram',
                    'description': 'Samples',
                    'address': 0x1000,
                    'depth': 128,
                },
                {
                    'name': 'CTRL',
                    'type': 'register',
                    'description': 'Control',
                    'address': 0x0000,
                    'bitfields': [
                        {'name': 'EN', 'description': 'Enable', 'lsb': 0, 'width': 1, 'access': 'rw', 'hardware': 'o'}
                    ],
                },
            ]
        }
        in_file = tmp_path / ('unordered.' + fmt)
        out_file = tmp_path / ('ordered.' + fmt)
        _write_format_file(in_file, src_data, fmt)

        rmap1 = RegisterMap()
        rmap1.read_file(str(in_file))
        assert rmap1.entry_names == ['CTRL', 'SAMPLE_RAM', 'STATUS', 'CONFIG_RAM']
        assert 'type' not in rmap1['CTRL'].etc
        assert 'type' not in rmap1['STATUS'].etc

        _dump_rmap(rmap1, out_file, fmt)
        parsed = yaml.safe_load(out_file.read_text()) if fmt == 'yaml' else json.loads(out_file.read_text())
        assert [e['name'] for e in parsed['regmap']] == ['CTRL', 'SAMPLE_RAM', 'STATUS', 'CONFIG_RAM']
        assert 'type' not in parsed['regmap'][0]
        assert 'type' not in parsed['regmap'][2]

        rmap2 = RegisterMap()
        rmap2.read_file(str(out_file))
        assert rmap1 == rmap2

    @pytest.mark.parametrize('fmt', ['yaml', 'json'])
    def test_auto_increment_addresses_in_file(self, fmt, tmp_path):
        cfg = config.default_globcfg()
        cfg['address_increment'] = 'data_width'
        cfg['address_alignment'] = 'data_width'
        config.set_globcfg(cfg)

        src_data = {
            'regmap': [
                {
                    'name': 'CTRL',
                    'description': 'Control',
                    'address': 0x0,
                    'bitfields': [
                        {'name': 'EN', 'description': 'Enable', 'lsb': 0, 'width': 1, 'access': 'rw', 'hardware': 'o'}
                    ],
                },
                {
                    'name': 'RAM_A',
                    'type': 'ram',
                    'description': 'Auto-placed RAM A',
                    'depth': 300,
                },
                {
                    'name': 'STATUS',
                    'description': 'Auto-placed status',
                    'bitfields': [
                        {'name': 'RDY', 'description': 'Ready', 'lsb': 0, 'width': 1, 'access': 'ro', 'hardware': 'i'}
                    ],
                },
                {
                    'name': 'RAM_B',
                    'type': 'ram',
                    'description': 'Auto-placed RAM B',
                    'depth': 1,
                },
            ]
        }
        in_file = tmp_path / ('auto_in.' + fmt)
        out_file = tmp_path / ('auto_out.' + fmt)
        _write_format_file(in_file, src_data, fmt)

        rmap1 = RegisterMap()
        rmap1.read_file(str(in_file))
        assert rmap1['CTRL'].address == 0x0
        assert rmap1['RAM_A'].address == 0x4
        assert rmap1['STATUS'].address == 0x4b4
        assert rmap1['RAM_B'].address == 0x4b8

        _dump_rmap(rmap1, out_file, fmt)
        rmap2 = RegisterMap()
        rmap2.read_file(str(out_file))
        assert rmap1 == rmap2

    def test_read_file_clears_previous_rams_and_handles_empty_regmap(self, tmp_path):
        rmap = RegisterMap()
        rmap.add_rams(Ram('OLD_RAM', 'Old', 0x1000, 16))
        assert rmap.has_rams is True

        empty_yaml = tmp_path / 'empty.yaml'
        _write_format_file(empty_yaml, {'regmap': []}, 'yaml')
        rmap.read_file(str(empty_yaml))
        assert rmap.has_rams is False
        assert rmap.regs == []
        assert rmap.rams == []


class TestYamlJsonInvalidSchemas:
    """Negative schema validation tests for YAML and JSON inputs."""

    @pytest.mark.parametrize('fmt', ['yaml', 'json'])
    @pytest.mark.parametrize('bad_type', ['fifo', 'rom', 'RAM', 'Register', '', None, 123, True, ['ram']])
    def test_invalid_entry_type_raises_value_error(self, fmt, bad_type, tmp_path):
        payload = {
            'regmap': [
                {'name': 'BAD_ENTRY', 'type': bad_type, 'address': 0x0, 'depth': 16},
            ]
        }
        f = tmp_path / ('bad_type.' + fmt)
        _write_format_file(f, payload, fmt)

        rmap = RegisterMap()
        with pytest.raises(ValueError, match="Invalid entry type"):
            rmap.read_file(str(f))

    @pytest.mark.parametrize('fmt', ['yaml', 'json'])
    @pytest.mark.parametrize('bitfields_val', [
        [],
        None,
        [{'name': 'F0', 'description': 'Field', 'lsb': 0, 'width': 1, 'access': 'rw', 'hardware': 'o'}],
    ])
    def test_ram_forbidden_bitfields_raises_value_error(self, fmt, bitfields_val, tmp_path):
        payload = {
            'regmap': [
                {
                    'name': 'BAD_RAM',
                    'type': 'ram',
                    'description': 'Has bitfields',
                    'address': 0x1000,
                    'depth': 64,
                    'bitfields': bitfields_val,
                },
            ]
        }
        f = tmp_path / ('bad_bf.' + fmt)
        _write_format_file(f, payload, fmt)

        rmap = RegisterMap()
        with pytest.raises(ValueError, match="bitfields"):
            rmap.read_file(str(f))

    @pytest.mark.parametrize('fmt', ['yaml', 'json'])
    @pytest.mark.parametrize('entry', [
        {'name': 'NO_DEPTH', 'type': 'ram', 'address': 0x1000},
        {'name': 'NULL_DEPTH', 'type': 'ram', 'address': 0x1000, 'depth': None},
    ])
    def test_ram_missing_depth_raises_value_error(self, fmt, entry, tmp_path):
        f = tmp_path / ('missing_depth.' + fmt)
        _write_format_file(f, {'regmap': [entry]}, fmt)

        rmap = RegisterMap()
        with pytest.raises(ValueError, match="depth"):
            rmap.read_file(str(f))

    @pytest.mark.parametrize('fmt', ['yaml', 'json'])
    @pytest.mark.parametrize('bad_depth', [0, -1, -64, True, False, '0', '-4', 'abc', 1.5])
    def test_ram_invalid_depth_raises_value_error(self, fmt, bad_depth, tmp_path):
        payload = {
            'regmap': [
                {'name': 'BAD_DEPTH_RAM', 'type': 'ram', 'address': 0x1000, 'depth': bad_depth},
            ]
        }
        f = tmp_path / ('bad_depth.' + fmt)
        _write_format_file(f, payload, fmt)

        rmap = RegisterMap()
        with pytest.raises(ValueError):
            rmap.read_file(str(f))

    @pytest.mark.parametrize('fmt', ['yaml', 'json'])
    @pytest.mark.parametrize('bad_width', [8, 16, 64, 0, True, False, None, '16', 'abc', 32.5])
    def test_ram_conflicting_width_raises_value_error(self, fmt, bad_width, tmp_path):
        payload = {
            'regmap': [
                {
                    'name': 'BAD_WIDTH_RAM',
                    'type': 'ram',
                    'address': 0x1000,
                    'depth': 64,
                    'width': bad_width,
                },
            ]
        }
        f = tmp_path / ('bad_width.' + fmt)
        _write_format_file(f, payload, fmt)

        rmap = RegisterMap()
        with pytest.raises(ValueError):
            rmap.read_file(str(f))

    @pytest.mark.parametrize('fmt', ['yaml', 'json'])
    @pytest.mark.parametrize('entry', [
        {'type': 'ram', 'address': 0x1000, 'depth': 64},
        {'name': None, 'type': 'ram', 'address': 0x1000, 'depth': 64},
        {'name': '', 'type': 'ram', 'address': 0x1000, 'depth': 64},
        {'name': 123, 'type': 'ram', 'address': 0x1000, 'depth': 64},
    ])
    def test_ram_missing_or_invalid_name_raises_value_error(self, fmt, entry, tmp_path):
        f = tmp_path / ('bad_name.' + fmt)
        _write_format_file(f, {'regmap': [entry]}, fmt)

        rmap = RegisterMap()
        with pytest.raises(ValueError, match="name"):
            rmap.read_file(str(f))

    @pytest.mark.parametrize('fmt', ['yaml', 'json'])
    @pytest.mark.parametrize('bad_payload', [
        {'regmap': None},
        {'regmap': {}},
        {'regmap': ['not_a_mapping']},
    ])
    def test_malformed_regmap_container_raises_value_error(self, fmt, bad_payload, tmp_path):
        f = tmp_path / ('malformed.' + fmt)
        _write_format_file(f, bad_payload, fmt)

        rmap = RegisterMap()
        with pytest.raises(ValueError):
            rmap.read_file(str(f))

    @pytest.mark.parametrize('fmt', ['yaml', 'json'])
    def test_unaligned_overlapping_and_duplicate_entries_in_file(self, fmt, tmp_path):
        # Unaligned RAM address
        f_align = tmp_path / ('unaligned.' + fmt)
        _write_format_file(f_align, {
            'regmap': [{'name': 'MEM', 'type': 'ram', 'address': 0x2, 'depth': 16}]
        }, fmt)
        with pytest.raises(AssertionError):
            RegisterMap().read_file(str(f_align))

        # Overlapping Register and RAM
        f_ovl = tmp_path / ('overlap.' + fmt)
        _write_format_file(f_ovl, {
            'regmap': [
                {'name': 'MEM', 'type': 'ram', 'address': 0x1000, 'depth': 16},
                {
                    'name': 'CTRL',
                    'address': 0x1010,
                    'bitfields': [{'name': 'EN', 'lsb': 0, 'width': 1, 'access': 'rw', 'hardware': 'o'}],
                },
            ]
        }, fmt)
        with pytest.raises(AssertionError):
            RegisterMap().read_file(str(f_ovl))

        # Case-insensitive duplicate name between Register and RAM
        f_dup = tmp_path / ('dup.' + fmt)
        _write_format_file(f_dup, {
            'regmap': [
                {
                    'name': 'SHARED',
                    'address': 0x0,
                    'bitfields': [{'name': 'EN', 'lsb': 0, 'width': 1, 'access': 'rw', 'hardware': 'o'}],
                },
                {'name': 'shared', 'type': 'ram', 'address': 0x1000, 'depth': 16},
            ]
        }, fmt)
        with pytest.raises(AssertionError):
            RegisterMap().read_file(str(f_dup))

        # Invalid VHDL keyword name caught on validate() / serialize()
        f_kw = tmp_path / ('vhdl_kw.' + fmt)
        _write_format_file(f_kw, {
            'regmap': [{'name': 'SIGNAL', 'type': 'ram', 'address': 0x1000, 'depth': 16}]
        }, fmt)
        rmap_kw = RegisterMap()
        rmap_kw.read_file(str(f_kw))
        with pytest.raises(AssertionError):
            rmap_kw.validate()
        with pytest.raises(AssertionError):
            _dump_rmap(rmap_kw, tmp_path / ('out.' + fmt), fmt)
