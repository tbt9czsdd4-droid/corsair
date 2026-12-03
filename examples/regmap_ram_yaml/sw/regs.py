#!/usr/bin/env python3
# -*- coding: utf-8 -*-

""" Created with Corsair vgit-latest

Control/status register map.
"""


class _RegCtrl:
    def __init__(self, rmap):
        self._rmap = rmap

    @property
    def enable(self):
        """Enable processing"""
        rdata = self._rmap._if.read(self._rmap.CTRL_ADDR)
        return (rdata >> self._rmap.CTRL_ENABLE_POS) & self._rmap.CTRL_ENABLE_MSK

    @enable.setter
    def enable(self, val):
        rdata = self._rmap._if.read(self._rmap.CTRL_ADDR)
        rdata = rdata & (~(self._rmap.CTRL_ENABLE_MSK << self._rmap.CTRL_ENABLE_POS))
        rdata = rdata | (val << self._rmap.CTRL_ENABLE_POS)
        self._rmap._if.write(self._rmap.CTRL_ADDR, rdata)


class _RegStatus:
    def __init__(self, rmap):
        self._rmap = rmap

    @property
    def ready(self):
        """Processing ready"""
        rdata = self._rmap._if.read(self._rmap.STATUS_ADDR)
        return (rdata >> self._rmap.STATUS_READY_POS) & self._rmap.STATUS_READY_MSK


class _RamRegion:
    """Accessor for a 32-bit word-addressed memory-mapped RAM region."""

    _WORD_MASK = 0xffffffff

    def __init__(self, rmap, name, base_addr, depth, word_bytes=4):
        self._rmap = rmap
        self._name = name
        self._base_addr = base_addr
        self._depth = depth
        self._word_bytes = word_bytes

    @property
    def name(self):
        return self._name

    @property
    def base_addr(self):
        return self._base_addr

    @property
    def depth(self):
        return self._depth

    @property
    def word_bytes(self):
        return self._word_bytes

    @property
    def size(self):
        return self._depth * self._word_bytes

    @property
    def end_addr(self):
        return self._base_addr + self.size - 1

    def __len__(self):
        return self._depth

    def __repr__(self):
        return "_RamRegion(name=%r, base_addr=0x%x, depth=%d, word_bytes=%d)" % (
            self._name, self._base_addr, self._depth, self._word_bytes
        )

    def _check_index(self, idx):
        if isinstance(idx, bool) or not isinstance(idx, int):
            raise TypeError(
                "RAM '%s' word index must be an int, got %s" % (self._name, type(idx).__name__)
            )
        if idx < 0 or idx >= self._depth:
            raise IndexError(
                "RAM '%s' word index %d out of range [0, %d)" % (self._name, idx, self._depth)
            )
        return idx

    def _check_value(self, val):
        if isinstance(val, bool) or not isinstance(val, int):
            raise TypeError(
                "RAM '%s' word value must be an int, got %s" % (self._name, type(val).__name__)
            )
        if val < 0 or val > self._WORD_MASK:
            raise ValueError(
                "RAM '%s' word value %d out of unsigned 32-bit range [0, 0xffffffff]" % (self._name, val)
            )
        return val

    def _word_addr(self, idx):
        self._check_index(idx)
        return self._base_addr + idx * self._word_bytes

    def _resolve_slice(self, key):
        for bound_name, bound in (('start', key.start), ('stop', key.stop), ('step', key.step)):
            if bound is not None and (isinstance(bound, bool) or not isinstance(bound, int)):
                raise TypeError(
                    "RAM '%s' slice %s must be an int or None, got %s" % (
                        self._name, bound_name, type(bound).__name__
                    )
                )
        step = 1 if key.step is None else key.step
        if step == 0:
            raise ValueError("RAM '%s' slice step cannot be zero" % self._name)
        if step > 0:
            start = 0 if key.start is None else key.start
            stop = self._depth if key.stop is None else key.stop
            if start < 0 or start > self._depth or stop < 0 or stop > self._depth:
                raise IndexError(
                    "RAM '%s' slice %r out of bounds for depth %d" % (self._name, key, self._depth)
                )
        else:
            start = (self._depth - 1) if key.start is None else key.start
            stop = -1 if key.stop is None else key.stop
            if start < 0 or start >= self._depth:
                raise IndexError(
                    "RAM '%s' slice %r out of bounds for depth %d" % (self._name, key, self._depth)
                )
            if key.stop is not None and (stop < 0 or stop >= self._depth):
                raise IndexError(
                    "RAM '%s' slice %r out of bounds for depth %d" % (self._name, key, self._depth)
                )
        return range(start, stop, step)

    def _collect_values(self, vals):
        if isinstance(vals, (str, bytes, bytearray)):
            raise TypeError(
                "RAM '%s' expects an iterable of int word values, got %s" % (self._name, type(vals).__name__)
            )
        try:
            return list(vals)
        except TypeError:
            raise TypeError(
                "RAM '%s' expects an iterable of int word values, got %s" % (self._name, type(vals).__name__)
            ) from None

    def read(self, idx):
        addr = self._word_addr(idx)
        return self._rmap._if.read(addr) & self._WORD_MASK

    def write(self, idx, val):
        addr = self._word_addr(idx)
        checked = self._check_value(val)
        self._rmap._if.write(addr, checked)

    def read_block(self, start, count):
        if isinstance(start, bool) or not isinstance(start, int):
            raise TypeError(
                "RAM '%s' start index must be an int, got %s" % (self._name, type(start).__name__)
            )
        if isinstance(count, bool) or not isinstance(count, int):
            raise TypeError(
                "RAM '%s' count must be an int, got %s" % (self._name, type(count).__name__)
            )
        if count < 0:
            raise ValueError("RAM '%s' count must be non-negative, got %d" % (self._name, count))
        if start < 0 or start > self._depth or start + count > self._depth:
            raise IndexError(
                "RAM '%s' block [%d:%d] out of range [0, %d]" % (self._name, start, start + count, self._depth)
            )
        return [
            self._rmap._if.read(self._base_addr + (start + i) * self._word_bytes) & self._WORD_MASK
            for i in range(count)
        ]

    def write_block(self, start, vals):
        if isinstance(start, bool) or not isinstance(start, int):
            raise TypeError(
                "RAM '%s' start index must be an int, got %s" % (self._name, type(start).__name__)
            )
        raw_vals = self._collect_values(vals)
        if start < 0 or start > self._depth or start + len(raw_vals) > self._depth:
            raise IndexError(
                "RAM '%s' block [%d:%d] out of range [0, %d]" % (
                    self._name, start, start + len(raw_vals), self._depth
                )
            )
        checked_vals = [self._check_value(v) for v in raw_vals]
        for offset, val in enumerate(checked_vals):
            self._rmap._if.write(self._base_addr + (start + offset) * self._word_bytes, val)

    def __getitem__(self, key):
        if isinstance(key, slice):
            indices = self._resolve_slice(key)
            return [
                self._rmap._if.read(self._base_addr + idx * self._word_bytes) & self._WORD_MASK
                for idx in indices
            ]
        return self.read(key)

    def __setitem__(self, key, val):
        if isinstance(key, slice):
            indices = self._resolve_slice(key)
            raw_vals = self._collect_values(val)
            if len(raw_vals) != len(indices):
                raise ValueError(
                    "RAM '%s' slice assignment length mismatch: expected %d values, got %d" % (
                        self._name, len(indices), len(raw_vals)
                    )
                )
            checked_vals = [self._check_value(v) for v in raw_vals]
            for idx, word in zip(indices, checked_vals):
                self._rmap._if.write(self._base_addr + idx * self._word_bytes, word)
            return
        self.write(key, val)


class RegMap:
    """Control/Status register map"""

    # CTRL - Control register
    CTRL_ADDR = 0x0000
    CTRL_ENABLE_POS = 0
    CTRL_ENABLE_MSK = 0x1

    # SAMPLE_RAM - Shared sample memory (RAM, 1024 x 32-bit)
    SAMPLE_RAM_ADDR = 0x1000
    SAMPLE_RAM_DEPTH = 1024
    SAMPLE_RAM_SIZE = 4096
    SAMPLE_RAM_END_ADDR = 0x1fff

    # STATUS - Status register
    STATUS_ADDR = 0x2000
    STATUS_READY_POS = 0
    STATUS_READY_MSK = 0x1

    # CONFIG_RAM - Shared configuration memory (RAM, 256 x 32-bit)
    CONFIG_RAM_ADDR = 0x3000
    CONFIG_RAM_DEPTH = 256
    CONFIG_RAM_SIZE = 1024
    CONFIG_RAM_END_ADDR = 0x33ff

    def __init__(self, interface):
        self._if = interface
        self._sample_ram = _RamRegion(self, 'SAMPLE_RAM', self.SAMPLE_RAM_ADDR, self.SAMPLE_RAM_DEPTH)
        self._config_ram = _RamRegion(self, 'CONFIG_RAM', self.CONFIG_RAM_ADDR, self.CONFIG_RAM_DEPTH)

    @property
    def ctrl(self):
        """Control register"""
        return self._if.read(self.CTRL_ADDR)

    @ctrl.setter
    def ctrl(self, val):
        self._if.write(self.CTRL_ADDR, val)

    @property
    def ctrl_bf(self):
        return _RegCtrl(self)

    @property
    def sample_ram(self):
        """Shared sample memory"""
        return self._sample_ram

    @property
    def status(self):
        """Status register"""
        return self._if.read(self.STATUS_ADDR)

    @property
    def status_bf(self):
        return _RegStatus(self)

    @property
    def config_ram(self):
        """Shared configuration memory"""
        return self._config_ram
