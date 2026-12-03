#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Memory-mapped dual-port RAM region
"""

import keyword
import re
from . import utils


_IDENT_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_]*$')

# IEEE Std 1076-1993 / 2008 reserved words (lowercase)
VHDL_RESERVED_WORDS = frozenset({
    'abs', 'access', 'after', 'alias', 'all', 'and', 'architecture', 'array',
    'assert', 'assume', 'assume_guarantee', 'attribute', 'begin', 'block',
    'body', 'buffer', 'bus', 'case', 'component', 'configuration', 'constant',
    'context', 'cover', 'default', 'disconnect', 'downto', 'else', 'elsif',
    'end', 'entity', 'exit', 'fairness', 'file', 'for', 'force', 'function',
    'generate', 'generic', 'group', 'guarded', 'if', 'impure', 'in',
    'inertial', 'inout', 'is', 'label', 'library', 'linkage', 'literal',
    'loop', 'map', 'mod', 'nand', 'new', 'next', 'nor', 'not', 'null', 'of',
    'on', 'open', 'or', 'others', 'out', 'package', 'parameter', 'port',
    'postponed', 'procedure', 'process', 'property', 'protected', 'pure',
    'range', 'record', 'register', 'reject', 'release', 'rem', 'report',
    'restrict', 'restrict_guarantee', 'return', 'rol', 'ror', 'select',
    'sequence', 'severity', 'shared', 'signal', 'sla', 'sll', 'sra', 'srl',
    'strong', 'subtype', 'then', 'to', 'transport', 'type', 'unaffected',
    'units', 'until', 'use', 'variable', 'vmode', 'vprop', 'vunit', 'wait',
    'when', 'while', 'with', 'xnor', 'xor',
})


def validate_identifier(name, kind='RAM'):
    """Validate that an entry name is a legal VHDL and Python identifier."""
    assert name, "Empty %s name is not allowed!" % kind
    assert _IDENT_RE.match(name), \
        "%s name '%s' is not a valid identifier (must match ^[A-Za-z][A-Za-z0-9_]*$)!" % (kind, name)
    assert not name.endswith('_'), \
        "%s name '%s' cannot end with '_' (illegal in VHDL)!" % (kind, name)
    assert '__' not in name, \
        "%s name '%s' cannot contain consecutive '__' (illegal in VHDL)!" % (kind, name)
    assert not keyword.iskeyword(name) and not keyword.iskeyword(name.lower()), \
        "%s name '%s' cannot be a Python keyword!" % (kind, name)
    assert name.lower() not in VHDL_RESERVED_WORDS, \
        "%s name '%s' cannot be a VHDL reserved word!" % (kind, name)


class Ram():
    """True dual-port 32-bit memory-mapped RAM region.

    :param name: RAM region name
    :type name: str
    :param description: RAM region description
    :type description: str
    :param address: Base byte address offset
    :type address: int, None
    :param depth: Number of 32-bit words
    :type depth: int, None
    """

    def __init__(self, name='ram0', description='', address=None, depth=None, **args):
        if 'bitfields' in args:
            raise ValueError("'bitfields' is not allowed on RAM '%s'!" % name)
        if 'width' in args:
            w = args.pop('width')
            if isinstance(w, bool):
                raise ValueError("'width' attribute cannot be 'bool' for '%s' RAM!" % name)
            w_int = utils.str2int(w)
            if w_int != 32:
                raise ValueError("RAM '%s' only supports width=32, but '%s' was provided!" % (name, w))

        self.name = name
        self.description = description
        self.address = address
        self.depth = depth
        self.etc = args

    def __eq__(self, other):
        if self.__class__ != other.__class__:
            if getattr(other, 'entry_type', None) == 'register':
                return False
            raise TypeError("Failed to compare '%s' with '%s'!" % (repr(self), repr(other)))
        else:
            return self.as_dict() == other.as_dict()

    def __ne__(self, other):
        if self.__class__ != other.__class__:
            if getattr(other, 'entry_type', None) == 'register':
                return True
            raise TypeError("Failed to compare '%s' with '%s'!" % (repr(self), repr(other)))
        else:
            return not self.__eq__(other)

    def __repr__(self):
        return 'Ram(%s, %s, %s, %s)' % (
            repr(self.name), repr(self.description), repr(self.address), repr(self.depth))

    def __str__(self):
        return self.as_str()

    def as_str(self, indent=''):
        """Create an indented string with the information about the RAM region."""
        if self.address is not None and self.end_address is not None:
            addr_str = '0x%x..0x%x' % (self.address, self.end_address)
        elif self.address is not None:
            addr_str = '0x%x' % self.address
        else:
            addr_str = 'None'
        depth_str = '%d x 32b' % self.depth if self.depth is not None else 'None'
        return indent + '(%s) %s [RAM, %s]: %s' % (addr_str, self.name, depth_str, self.description)

    def as_dict(self):
        """Create a dictionary with the key attributes of the RAM region."""
        d = {
            'name': self.name,
            'type': 'ram',
            'description': self.description,
            'address': self.address,
            'depth': self.depth,
        }
        d.update(self.etc)
        return d

    @property
    def name(self):
        """Name of the RAM region."""
        return utils.force_name_case(self._name)

    @name.setter
    def name(self, value):
        if not utils.is_str(value):
            raise ValueError("'name' attribute has to be 'str', but '%s' provided for the RAM!" % type(value))
        self._name = value

    @property
    def description(self):
        """Description of the RAM region."""
        return self._description

    @description.setter
    def description(self, value):
        if not utils.is_str(value):
            raise ValueError("'description' attribute has to be 'str', but '%s' provided for '%s' RAM!" %
                             (type(value), self.name))
        self._description = value

    @property
    def address(self):
        """Base byte address of the RAM region."""
        return self._address

    @address.setter
    def address(self, value):
        if isinstance(value, bool):
            raise ValueError("'address' attribute cannot be 'bool' for '%s' RAM!" % self.name)
        self._address = utils.str2int(value)

    @property
    def depth(self):
        """Number of 32-bit words in the RAM region."""
        return self._depth

    @depth.setter
    def depth(self, value):
        if isinstance(value, bool):
            raise ValueError("'depth' attribute cannot be 'bool' for '%s' RAM!" % self.name)
        val = utils.str2int(value)
        if val is not None and val < 1:
            raise ValueError("'depth' attribute must be a positive integer (>= 1), but '%s' provided for '%s' RAM!" %
                             (value, self.name))
        self._depth = val

    @property
    def entry_type(self):
        """Type of address-map entry."""
        return 'ram'

    @property
    def width(self):
        """Word width in bits (fixed at 32)."""
        return 32

    @property
    def word_bytes(self):
        """Word size in bytes (fixed at 4)."""
        return 4

    @property
    def size(self):
        """Total byte size of the RAM region (depth * 4)."""
        if self.depth is None:
            return None
        return self.depth * self.word_bytes

    @property
    def last_word_address(self):
        """Byte address of the last 32-bit word in the RAM region."""
        if self.address is None or self.depth is None:
            return None
        return self.address + (self.depth - 1) * self.word_bytes

    @property
    def end_address(self):
        """Inclusive last byte address occupied by the RAM region."""
        if self.address is None or self.depth is None:
            return None
        return self.address + self.size - 1

    @property
    def addr_width(self):
        """Word-address port width in bits (>= 1)."""
        if self.depth is None:
            return None
        return max(1, (self.depth - 1).bit_length())

    @property
    def access(self):
        """Access mode of the RAM region."""
        return 'rw'

    def validate(self):
        """Validate parameters of the RAM region."""
        # name
        validate_identifier(self.name, kind='RAM')

        # address
        assert not isinstance(self.address, bool) and utils.is_non_neg_int(self.address), \
            "Address value '%s' for RAM '%s' is wrong! Only non-negative integers are allowed." % (
                self.address, self.name)
        assert (self.address % self.word_bytes) == 0, \
            "Address value '0x%x' for RAM '%s' must be 4-byte aligned!" % (self.address, self.name)

        # depth
        assert not isinstance(self.depth, bool) and utils.is_pos_int(self.depth), \
            "Depth value '%s' for RAM '%s' is wrong! Only positive integers (>= 1) are allowed." % (
                self.depth, self.name)
