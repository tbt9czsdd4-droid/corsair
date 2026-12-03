#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Register map
"""

from . import utils
from . import config
from .reg import Register
from .ram import Ram, validate_identifier
from .bitfield import BitField
from .enum import EnumValue
import json
import math
import yaml


class RegisterMap():
    """CSR map"""

    def __init__(self):
        self._regs = []
        self._rams = []

    def __eq__(self, other):
        if self.__class__ != other.__class__:
            raise TypeError("Failed to compare '%s' with '%s'!" % (repr(self), repr(other)))
        else:
            return self.as_dict() == other.as_dict()

    def __ne__(self, other):
        if self.__class__ != other.__class__:
            raise TypeError("Failed to compare '%s' with '%s'!" % (repr(self), repr(other)))
        else:
            return not self.__eq__(other)

    def __repr__(self):
        return 'RegisterMap()'

    def __str__(self):
        return self.as_str()

    def as_str(self, indent=''):
        """Create indented string with the information about register map."""
        inner_indent = indent + '  '
        entries = [entry.as_str(inner_indent) for entry in self.entries]
        entries_str = '\n'.join(entries) if entries else inner_indent + 'empty'
        return indent + 'register map:\n' + entries_str

    def as_dict(self):
        """Return register map as a dictionary."""
        return {entry.name: entry.as_dict() for entry in self.entries}

    def __len__(self):
        """Calculate number of the registers"""
        return len(self._regs)

    def __iter__(self):
        """Create iterator over registers"""
        return iter(self._regs)

    def __getitem__(self, key):
        """Get register or RAM by name, or register by index"""
        try:
            if isinstance(key, str):
                key_cased = utils.force_name_case(key)
                return next(entry for entry in self.entries if entry.name == key_cased)
            else:
                return self._regs[key]
        except (StopIteration, TypeError, KeyError, IndexError):
            raise KeyError("There is no register or RAM with a name/index '%s'!" % (key))

    def __setitem__(self, key, value):
        """Set register by key"""
        raise KeyError("Not able to set '%s' register directly!"
                       " Try use add_registers() or add_rams() method." % (key))

    @property
    def reg_names(self):
        """List with all register names."""
        return [reg.name for reg in self]

    @property
    def rams(self):
        """List with RAM objects."""
        return self._rams

    @property
    def ram_names(self):
        """List with all RAM names."""
        return [ram.name for ram in self._rams]

    @property
    def has_rams(self):
        """True if register map contains at least one RAM region."""
        return bool(self._rams)

    @property
    def entries(self):
        """List with all register and RAM entries sorted by ascending address."""
        return sorted(
            self._regs + self._rams,
            key=lambda e: (e.address is None, e.address if e.address is not None else 0),
        )

    @property
    def entry_names(self):
        """List with all entry names (registers and RAMs) in ascending address order."""
        return [entry.name for entry in self.entries]

    @staticmethod
    def _get_address_increment():
        if config.globcfg['address_increment'] == 'data_width':
            return config.globcfg['data_width'] // 8
        return config.globcfg['address_increment']

    @staticmethod
    def _get_address_alignment():
        if config.globcfg['address_alignment'] == 'none':
            return 1
        elif config.globcfg['address_alignment'] == 'data_width':
            return config.globcfg['data_width'] // 8
        return config.globcfg['address_alignment']

    @staticmethod
    def _reg_end_address(reg):
        return reg.address + (config.globcfg['data_width'] // 8) - 1

    def _addr_resolve(self, entry):
        """Resolve address for a register or RAM with no address."""
        kind = 'RAM' if isinstance(entry, Ram) else 'Register'
        assert len(self.entries) != 0, \
            "%s '%s' with no address is not allowed to be the first entry in a map!" % (kind, entry.name)
        assert config.globcfg['address_increment'] != 'none', \
            "%s '%s' with no address is not allowed when address auto increment is disabled!" % (kind, entry.name)

        prev = self.entries[-1]
        addr_step = self._get_address_increment()

        if isinstance(prev, Ram):
            next_addr = prev.address + prev.size
            align_val = self._get_address_alignment()
            step = addr_step if addr_step > 4 else 1
            align = align_val if align_val > 1 else 1
            granularity = math.lcm(step, align)
            if granularity > 1:
                next_addr = ((next_addr + granularity - 1) // granularity) * granularity
            entry.address = next_addr
        else:
            entry.address = prev.address + addr_step

    def _addr_check_alignment(self, entry):
        """Check address alignment."""
        align_val = self._get_address_alignment()
        if isinstance(entry, Ram):
            assert not isinstance(entry.address, bool) and utils.is_non_neg_int(entry.address), \
                "Address value '%s' for RAM '%s' is wrong! Only non-negative integers are allowed." % (
                    entry.address, entry.name)
            assert (entry.address % 4) == 0, \
                "RAM '%s' with address '0x%x' must be 4-byte aligned!" % (entry.name, entry.address)
            if align_val > 4:
                assert (entry.address % align_val) == 0, \
                    "RAM '%s' with address '0x%x' is not %d bytes aligned!" % (entry.name, entry.address, align_val)
        else:
            assert (entry.address % align_val) == 0, \
                "Register '%s' with address '%d' is not %d bytes alligned!" % (entry.name, entry.address, align_val)

    def _addr_check_conflicts(self, entry):
        if isinstance(entry, Ram):
            for other in self._rams:
                if entry.address <= other.end_address and other.address <= entry.end_address:
                    assert False, \
                        "RAM '%s' (0x%x..0x%x) overlaps with RAM '%s' (0x%x..0x%x)!" % (
                            entry.name, entry.address, entry.end_address,
                            other.name, other.address, other.end_address)
            for reg in self._regs:
                reg_end = self._reg_end_address(reg)
                if reg.address <= entry.end_address and reg_end >= entry.address:
                    assert False, \
                        "RAM '%s' (0x%x..0x%x) overlaps with register '%s' (0x%x..0x%x)!" % (
                            entry.name, entry.address, entry.end_address,
                            reg.name, reg.address, reg_end)
        else:
            addresses = [reg.address for reg in self._regs]
            if entry.address in addresses:
                conflict_reg = self._regs[addresses.index(entry.address)]
                assert False, "Register '%s' with address '%d' conflicts with register '%s' with the same address!" % \
                    (entry.name, entry.address, conflict_reg.name)
            reg_end = self._reg_end_address(entry)
            for ram in self._rams:
                if entry.address <= ram.end_address and reg_end >= ram.address:
                    assert False, \
                        "Register '%s' (0x%x..0x%x) overlaps with RAM '%s' (0x%x..0x%x)!" % (
                            entry.name, entry.address, reg_end,
                            ram.name, ram.address, ram.end_address)

    @property
    def regs(self):
        """List with register objects."""
        return self._regs

    def add_registers(self, new_regs):
        """Add list of registers.

        Register are automatically sorted and stored in the ascending order of addresses.
        """
        # hack to handle single elements
        new_regs = utils.listify(new_regs)

        # add registers to the list one by one
        for reg in new_regs:
            assert isinstance(reg, Register), \
                "Expected 'Register' object, but '%s' was provided!" % type(reg)
            # check case-insensitive existence across all entries
            existing_lower = [name.lower() for name in self.entry_names]
            assert reg.name.lower() not in existing_lower, \
                "Register with name '%s' conflicts with an existing entry!" % (reg.name)
            # apply calculated address if register address is empty
            if reg.address is None:
                self._addr_resolve(reg)
            # check address alignment
            self._addr_check_alignment(reg)
            # check address conflicts
            self._addr_check_conflicts(reg)
            # if we here - all is ok and register can be added
            try:
                # find position to insert register and not to break ascending order of addresses
                reg_idx = next(i for i, r in enumerate(self._regs) if r.address > reg.address)
                self._regs.insert(reg_idx, reg)
            except StopIteration:
                # when registers list is empty or all addresses are less than the current one
                self._regs.append(reg)
        return self

    def add_rams(self, new_rams):
        """Add RAM region or list of RAM regions.

        RAM regions are automatically sorted and stored in the ascending order of addresses.
        """
        new_rams = utils.listify(new_rams)

        for ram in new_rams:
            assert isinstance(ram, Ram), \
                "Expected 'Ram' object, but '%s' was provided!" % type(ram)
            assert ram.depth is not None and not isinstance(ram.depth, bool) and utils.is_pos_int(ram.depth), \
                "RAM '%s' must have a positive integer 'depth', but '%s' was provided!" % (ram.name, ram.depth)
            # check case-insensitive existence across all entries
            existing_lower = [name.lower() for name in self.entry_names]
            assert ram.name.lower() not in existing_lower, \
                "RAM with name '%s' conflicts with an existing entry!" % (ram.name)
            # apply calculated address if RAM address is empty
            if ram.address is None:
                self._addr_resolve(ram)
            # check address alignment
            self._addr_check_alignment(ram)
            # check address conflicts
            self._addr_check_conflicts(ram)
            # insert in ascending order of addresses
            try:
                ram_idx = next(i for i, r in enumerate(self._rams) if r.address > ram.address)
                self._rams.insert(ram_idx, ram)
            except StopIteration:
                self._rams.append(ram)
        return self

    def _validate_identifiers(self):
        """Validate VHDL/Python identifier legality and check for generated-name collisions."""
        for reg in self._regs:
            validate_identifier(reg.name, kind='Register')
        for ram in self._rams:
            validate_identifier(ram.name, kind='RAM')

        # Python RegMap class attribute / constant / property collisions
        py_names = {
            '__init__': 'RegMap.__init__',
            '_if': 'RegMap._if',
        }

        def claim_py(attr_name, owner):
            assert attr_name not in py_names, \
                "Python identifier '%s' (%s) collides with %s!" % (attr_name, owner, py_names[attr_name])
            py_names[attr_name] = owner

        for reg in self._regs:
            claim_py(reg.name.lower(), "register '%s' property" % reg.name)
            claim_py('%s_bf' % reg.name.lower(), "register '%s' bitfield property" % reg.name)
            claim_py('%s_ADDR' % reg.name.upper(), "register '%s' address constant" % reg.name)
            for bf in reg.bitfields:
                claim_py('%s_%s_POS' % (reg.name.upper(), bf.name.upper()),
                         "bitfield '%s.%s' position constant" % (reg.name, bf.name))
                claim_py('%s_%s_MSK' % (reg.name.upper(), bf.name.upper()),
                         "bitfield '%s.%s' mask constant" % (reg.name, bf.name))

        for ram in self._rams:
            claim_py(ram.name.lower(), "RAM '%s' property" % ram.name)
            claim_py('_%s' % ram.name.lower(), "RAM '%s' cache attribute" % ram.name)
            claim_py('%s_ADDR' % ram.name.upper(), "RAM '%s' address constant" % ram.name)
            claim_py('%s_DEPTH' % ram.name.upper(), "RAM '%s' depth constant" % ram.name)
            claim_py('%s_SIZE' % ram.name.upper(), "RAM '%s' size constant" % ram.name)
            claim_py('%s_END_ADDR' % ram.name.upper(), "RAM '%s' end address constant" % ram.name)

        # VHDL entity port and internal signal collisions (case-insensitive)
        vhdl_names = {}
        fixed_ports = (
            'clk', 'rst',
            'address', 'write', 'writedata', 'byteenable', 'read',
            'waitrequest', 'readdata', 'readdatavalid',
        )
        reserved_signals = (
            'waddr', 'wdata', 'wen', 'wstrb', 'wready',
            'raddr', 'ren', 'rdata', 'rvalid', 'rdata_ff', 'rvalid_ff',
            'any_ram_hit', 'ram_rvalid_ff', 'rd_busy_ff', 'rd_is_ram_ff',
            'rd_ram_sel_ff', 'rd_addr_ff', 'rd_accept', 'ram_hits_vec',
        )
        for p in fixed_ports:
            vhdl_names[p] = "reserved VHDL port '%s'" % p
        for s in reserved_signals:
            vhdl_names[s] = "reserved VHDL signal '%s'" % s

        def claim_vhdl(sig_name, owner):
            key = sig_name.lower()
            assert key not in vhdl_names, \
                "VHDL identifier '%s' (%s) collides with %s!" % (sig_name, owner, vhdl_names[key])
            vhdl_names[key] = owner

        for ram in self._rams:
            r = ram.name.lower()
            for suffix in ('addr', 'wdata', 'rdata', 'we'):
                claim_vhdl('ram_%s_%s' % (r, suffix), "RAM '%s' port" % ram.name)

        for reg in self._regs:
            r = reg.name.lower()
            claim_vhdl('csr_%s_rdata' % r, "register '%s' signal" % reg.name)
            if 'w' in reg.access:
                claim_vhdl('csr_%s_wen' % r, "register '%s' signal" % reg.name)
            if 'r' in reg.access:
                claim_vhdl('csr_%s_ren' % r, "register '%s' signal" % reg.name)
                claim_vhdl('csr_%s_ren_ff' % r, "register '%s' signal" % reg.name)
            for bf in reg.bitfields:
                b = bf.name.lower()
                bf_ports = []
                if 'a' in bf.hardware:
                    if 'i' in bf.hardware:
                        bf_ports.append('csr_%s_%s_raccess' % (r, b))
                    if 'o' in bf.hardware:
                        bf_ports.append('csr_%s_%s_waccess' % (r, b))
                if 'l' in bf.hardware:
                    bf_ports.append('csr_%s_%s_lock' % (r, b))
                if 'e' in bf.hardware:
                    bf_ports.append('csr_%s_%s_en' % (r, b))
                if 'c' in bf.hardware:
                    bf_ports.append('csr_%s_%s_clr' % (r, b))
                if 's' in bf.hardware:
                    bf_ports.append('csr_%s_%s_set' % (r, b))
                if 'q' in bf.hardware and 'r' in bf.access:
                    bf_ports.extend([
                        'csr_%s_%s_rvalid' % (r, b),
                        'csr_%s_%s_ren' % (r, b),
                        'csr_%s_%s_in' % (r, b),
                    ])
                if 'i' in bf.hardware:
                    bf_ports.append('csr_%s_%s_in' % (r, b))
                if 'o' in bf.hardware:
                    bf_ports.append('csr_%s_%s_out' % (r, b))
                if 'q' in bf.hardware and 'w' in bf.access:
                    bf_ports.extend([
                        'csr_%s_%s_out' % (r, b),
                        'csr_%s_%s_wready' % (r, b),
                        'csr_%s_%s_wen' % (r, b),
                    ])
                for port_name in dict.fromkeys(bf_ports):
                    claim_vhdl(port_name, "bitfield '%s.%s' port" % (reg.name, bf.name))
                claim_vhdl('csr_%s_%s_ff' % (r, b), "bitfield '%s.%s' signal" % (reg.name, bf.name))
                if 'r' in bf.access and 'q' in bf.hardware:
                    claim_vhdl('csr_%s_%s_rvalid_ff' % (r, b), "bitfield '%s.%s' signal" % (reg.name, bf.name))

    def validate(self):
        """Validate the register map."""
        for reg in self.regs:
            reg.validate()
        for ram in self.rams:
            ram.validate()

        # case-insensitive name uniqueness across all entries
        seen_names = {}
        for entry in self.entries:
            lower = entry.name.lower()
            assert lower not in seen_names, \
                "Entry '%s' name conflicts (case-insensitive) with '%s'!" % (entry.name, seen_names[lower])
            seen_names[lower] = entry.name

        if self.has_rams:
            # data width and address width bounds
            data_width = config.globcfg['data_width']
            address_width = config.globcfg['address_width']
            assert data_width == 32, \
                "RAM regions require global 'data_width' == 32, but current is %d!" % data_width
            assert address_width >= 2, \
                "RAM regions require global 'address_width' >= 2, but current is %d!" % address_width
            max_addr_space = 1 << address_width

            for ram in self._rams:
                self._addr_check_alignment(ram)
                assert ram.end_address < max_addr_space, \
                    "RAM '%s' end address (0x%x) exceeds %d-bit address space (< 0x%x)!" % (
                        ram.name, ram.end_address, address_width, max_addr_space)
            for reg in self._regs:
                reg_end = reg.address + 3
                assert reg_end < max_addr_space, \
                    "Register '%s' end address (0x%x) exceeds %d-bit address space (< 0x%x)!" % (
                        reg.name, reg_end, address_width, max_addr_space)

            # re-check pairwise address conflicts (catches post-add mutations)
            for i, r1 in enumerate(self._regs):
                for r2 in self._regs[i + 1:]:
                    assert r1.address != r2.address, \
                        "Register '%s' with address '%d' conflicts with register '%s' with the same address!" % (
                            r2.name, r2.address, r1.name)
            for i, ram1 in enumerate(self._rams):
                for ram2 in self._rams[i + 1:]:
                    assert not (ram1.address <= ram2.end_address and ram2.address <= ram1.end_address), \
                        "RAM '%s' (0x%x..0x%x) overlaps with RAM '%s' (0x%x..0x%x)!" % (
                            ram1.name, ram1.address, ram1.end_address,
                            ram2.name, ram2.address, ram2.end_address)
                for reg in self._regs:
                    reg_end = reg.address + 3
                    assert not (reg.address <= ram1.end_address and reg_end >= ram1.address), \
                        "Register '%s' (0x%x..0x%x) overlaps with RAM '%s' (0x%x..0x%x)!" % (
                            reg.name, reg.address, reg_end,
                            ram1.name, ram1.address, ram1.end_address)

            self._validate_identifiers()

    def read_file(self, path):
        """Read register map from file (based on extension)."""
        ext = utils.get_file_ext(path)
        if ext in ['.yaml', '.yml']:
            self.read_yaml(path)
        elif ext == '.json':
            self.read_json(path)
        elif ext == '.txt':
            self.read_txt(path)
        else:
            raise ValueError("Unknown extension '%s' of the file '%s'" % (ext, path))

    def read_json(self, path):
        """Read register map from JSON file."""
        with open(path, 'r') as f:
            data = json.load(f)
            self._fill_from_file_data(data['regmap'])

    def read_yaml(self, path):
        """Read register map from YAML file."""
        with open(path, 'r') as f:
            data = yaml.safe_load(f)
            self._fill_from_file_data(data['regmap'])

    def read_txt(self, path):
        """Read register map from text file."""
        with open(path, 'r') as f:
            raw_lines = f.readlines()
            data = []
            reg_start_idx = None
            for i, line in enumerate(raw_lines):
                if '-----' in line:
                    reg_start_idx = i + 1
                if reg_start_idx and i >= reg_start_idx:
                    # register with one bitfield template
                    reg = {"name": None, "description": None,
                           "bitfields": [{"width": None, "access": None, "hardware": None}]}
                    # prepare the line
                    line_data = [s.strip() for s in line.split("|")[1:-1]]
                    if len(line_data) != 7:
                        raise ValueError("Not enough / too much columns in line %d. Plese fix!" % (i + 1))
                    # extract register properties
                    if line_data[0]:  # address value can be ommited
                        reg["address"] = line_data[0]
                    reg["address"] = line_data[0] if line_data[0] else None
                    reg["name"] = line_data[1]
                    reg["bitfields"][0]["width"] = line_data[2]
                    reg["bitfields"][0]["access"] = line_data[3]
                    reg["bitfields"][0]["hardware"] = line_data[4]
                    if line_data[4]:  # reset value can be ommited
                        reg["bitfields"][0]["reset"] = line_data[5]
                    reg["description"] = line_data[6]
                    data.append(reg)
            if not reg_start_idx:
                raise ValueError("Can't find table with registers!")
            self._fill_from_file_data(data)

    def _fill_from_file_data(self, data):
        """Fill register map with data from file."""
        if not isinstance(data, list):
            raise ValueError("Expected 'regmap' to be a list of entries, got '%s'!" % type(data).__name__)
        self._regs = []
        self._rams = []
        for data_entry in data:
            if not isinstance(data_entry, dict):
                raise ValueError("Each regmap entry must be a mapping, got '%s'!" % type(data_entry).__name__)
            entry_type = data_entry.get('type', 'register')
            if not isinstance(entry_type, str) or entry_type not in ('register', 'ram'):
                raise ValueError("Invalid entry type '%s' for entry '%s'! Allowed types: 'register', 'ram'." %
                                 (entry_type, data_entry.get('name', '<unnamed>')))
            if entry_type == 'ram':
                if 'bitfields' in data_entry:
                    raise ValueError("'bitfields' is not allowed on RAM entry '%s'!" %
                                     data_entry.get('name', '<unnamed>'))
                if 'name' not in data_entry or data_entry['name'] is None or data_entry['name'] == '':
                    raise ValueError("Missing required 'name' attribute for RAM entry!")
                if 'depth' not in data_entry or data_entry['depth'] is None:
                    raise ValueError("Missing required 'depth' attribute for RAM entry '%s'!" %
                                     data_entry['name'])
                data_ram_filtered = {k: v for k, v in data_entry.items() if k != 'type'}
                ram = Ram(**data_ram_filtered)
                self.add_rams(ram)
            else:
                data_reg_filtered = {k: v for k, v in data_entry.items() if k not in ('bitfields', 'type')}
                reg = Register(**data_reg_filtered)
                for data_bf in data_entry['bitfields']:
                    data_bf_filtered = {k: v for k, v in data_bf.items() if k != 'enums'}
                    bf = BitField(**data_bf_filtered)
                    if 'enums' in data_bf.keys():
                        for data_enum in data_bf['enums']:
                            bf.add_enums(EnumValue(**data_enum))
                    reg.add_bitfields(bf)
                self.add_registers(reg)
