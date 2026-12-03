"""cocotb testbench for standalone_tdp_ram (real Quartus altsyncram model).

Verifies:
- Power-up zero initialization (power_up_uninitialized = "FALSE")
- Port A full-word writes and 1-cycle synchronous reads across boundaries
- All 16 Port A byteena_a combinations (0x0..0xF) verified from both Port A and Port B
- Port B full-word writes and 1-cycle synchronous reads
- Cross-port R/W coherence (A -> B and B -> A)
- Simultaneous same-address reads on Port A and Port B
- Concurrent different-address accesses (W/W, A-W/B-R, A-R/B-W) when depth >= 2
- Same-port read-during-write (NEW_DATA_NO_NBE_READ) on Port A and Port B
- Back-to-back pipelined reads confirming exact 1-cycle latency
"""

from __future__ import annotations

import os

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, ReadOnly, RisingEdge


def _get_depth() -> int:
    return int(os.environ["RAM_DEPTH"])


def _sample_addrs(depth: int) -> list[int]:
    if depth == 1:
        return [0]
    candidates = [0, 1, depth // 3, depth // 2, depth - 2, depth - 1]
    return sorted({a for a in candidates if 0 <= a < depth})


def _apply_be(old_val: int, new_val: int, be: int) -> int:
    result = old_val
    for byte_idx in range(4):
        if (be >> byte_idx) & 1:
            mask = 0xFF << (8 * byte_idx)
            result = (result & ~mask) | (new_val & mask)
    return result & 0xFFFFFFFF


async def _init_dut(dut) -> None:
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.a_addr.value = 0
    dut.a_wdata.value = 0
    dut.a_byteena.value = 0xF
    dut.a_we.value = 0
    dut.b_addr.value = 0
    dut.b_wdata.value = 0
    dut.b_we.value = 0
    await RisingEdge(dut.clk)
    await RisingEdge(dut.clk)


async def _write_a(dut, addr: int, data: int, be: int = 0xF) -> None:
    dut.a_addr.value = addr
    dut.a_wdata.value = data
    dut.a_byteena.value = be
    dut.a_we.value = 1
    dut.b_we.value = 0
    await RisingEdge(dut.clk)
    dut.a_we.value = 0


async def _write_b(dut, addr: int, data: int) -> None:
    dut.b_addr.value = addr
    dut.b_wdata.value = data
    dut.b_we.value = 1
    dut.a_we.value = 0
    await RisingEdge(dut.clk)
    dut.b_we.value = 0


async def _read_a(dut, addr: int) -> int:
    dut.a_addr.value = addr
    dut.a_we.value = 0
    dut.b_we.value = 0
    await RisingEdge(dut.clk)
    await ReadOnly()
    return int(dut.a_rdata.value)


async def _read_b(dut, addr: int) -> int:
    dut.b_addr.value = addr
    dut.a_we.value = 0
    dut.b_we.value = 0
    await RisingEdge(dut.clk)
    await ReadOnly()
    return int(dut.b_rdata.value)


@cocotb.test()
async def test_power_up_zero_initialized(dut) -> None:
    """Memory initializes to zero when power_up_uninitialized => FALSE."""
    depth = _get_depth()
    await _init_dut(dut)

    for addr in _sample_addrs(depth):
        dut.a_addr.value = addr
        dut.b_addr.value = addr
        dut.a_we.value = 0
        dut.b_we.value = 0
        await RisingEdge(dut.clk)
        await ReadOnly()
        assert int(dut.a_rdata.value) == 0, f"Port A initial word at {addr} != 0"
        assert int(dut.b_rdata.value) == 0, f"Port B initial word at {addr} != 0"
        await RisingEdge(dut.clk)


@cocotb.test()
async def test_cross_port_rw_and_simultaneous_reads(dut) -> None:
    """Verify Port A -> B, Port B -> A, and simultaneous same-address reads."""
    depth = _get_depth()
    addrs = _sample_addrs(depth)
    await _init_dut(dut)

    # Port A writes, then simultaneous same-address read on both ports
    expected: dict[int, int] = {}
    for idx, addr in enumerate(addrs):
        val = (0xA000_0001 + idx * 0x0102_0304 + addr) & 0xFFFFFFFF
        expected[addr] = val
        await _write_a(dut, addr, val, be=0xF)

    for addr in addrs:
        dut.a_addr.value = addr
        dut.b_addr.value = addr
        dut.a_we.value = 0
        dut.b_we.value = 0
        await RisingEdge(dut.clk)
        await ReadOnly()
        got_a = int(dut.a_rdata.value)
        got_b = int(dut.b_rdata.value)
        assert got_a == expected[addr], (
            f"Simultaneous read Port A mismatch at {addr}: got 0x{got_a:08X}, "
            f"expected 0x{expected[addr]:08X}"
        )
        assert got_b == expected[addr], (
            f"Simultaneous read Port B mismatch at {addr}: got 0x{got_b:08X}, "
            f"expected 0x{expected[addr]:08X}"
        )
        await RisingEdge(dut.clk)

    # Port B writes, then Port A and Port B read simultaneously
    for idx, addr in enumerate(addrs):
        val = (0x5B00_00F0 ^ (idx * 0x1122_3344) ^ (addr << 4)) & 0xFFFFFFFF
        expected[addr] = val
        await _write_b(dut, addr, val)

    for addr in addrs:
        dut.a_addr.value = addr
        dut.b_addr.value = addr
        dut.a_we.value = 0
        dut.b_we.value = 0
        await RisingEdge(dut.clk)
        await ReadOnly()
        got_a = int(dut.a_rdata.value)
        got_b = int(dut.b_rdata.value)
        assert got_a == expected[addr], (
            f"Port B->A mismatch at {addr}: got 0x{got_a:08X}, "
            f"expected 0x{expected[addr]:08X}"
        )
        assert got_b == expected[addr], (
            f"Port B->B mismatch at {addr}: got 0x{got_b:08X}, "
            f"expected 0x{expected[addr]:08X}"
        )
        await RisingEdge(dut.clk)


@cocotb.test()
async def test_all_16_byte_enables(dut) -> None:
    """Exercise all 16 Port A byteena_a patterns (0x0..0xF) and read back on both ports."""
    depth = _get_depth()
    await _init_dut(dut)

    for be in range(16):
        addr = be % depth
        base_val = (0xA1B2C3D4 ^ (be * 0x05030709)) & 0xFFFFFFFF
        new_val = (0x12345678 ^ (be * 0x11111111)) & 0xFFFFFFFF
        expected = _apply_be(base_val, new_val, be)

        # Initialize word via Port B (full word)
        await _write_b(dut, addr, base_val)
        # Apply byte-enabled write on Port A
        await _write_a(dut, addr, new_val, be=be)

        # Read back simultaneously on Port A and Port B
        dut.a_addr.value = addr
        dut.b_addr.value = addr
        dut.a_we.value = 0
        dut.b_we.value = 0
        await RisingEdge(dut.clk)
        await ReadOnly()
        got_a = int(dut.a_rdata.value)
        got_b = int(dut.b_rdata.value)
        assert got_a == expected, (
            f"byteena=0x{be:X} addr={addr} Port A: got 0x{got_a:08X}, "
            f"expected 0x{expected:08X} (base=0x{base_val:08X}, new=0x{new_val:08X})"
        )
        assert got_b == expected, (
            f"byteena=0x{be:X} addr={addr} Port B: got 0x{got_b:08X}, "
            f"expected 0x{expected:08X} (base=0x{base_val:08X}, new=0x{new_val:08X})"
        )
        await RisingEdge(dut.clk)


@cocotb.test()
async def test_same_port_rdw_and_pipelined_latency(dut) -> None:
    """Verify NEW_DATA_NO_NBE_READ same-port RDW and exact 1-cycle pipelined read latency."""
    depth = _get_depth()
    await _init_dut(dut)

    # Same-port RDW on Port A (full byte enable -> NEW_DATA)
    a_val = 0xCAFE_BABE
    dut.a_addr.value = 0
    dut.a_wdata.value = a_val
    dut.a_byteena.value = 0xF
    dut.a_we.value = 1
    dut.b_we.value = 0
    await RisingEdge(dut.clk)
    await ReadOnly()
    assert int(dut.a_rdata.value) == a_val, (
        f"Port A same-port RDW expected 0x{a_val:08X}, got 0x{int(dut.a_rdata.value):08X}"
    )
    await RisingEdge(dut.clk)
    dut.a_we.value = 0

    # Same-port RDW on Port B (-> NEW_DATA)
    b_val = 0xDEAD_BEEF
    dut.b_addr.value = depth - 1
    dut.b_wdata.value = b_val
    dut.b_we.value = 1
    dut.a_we.value = 0
    await RisingEdge(dut.clk)
    await ReadOnly()
    assert int(dut.b_rdata.value) == b_val, (
        f"Port B same-port RDW expected 0x{b_val:08X}, got 0x{int(dut.b_rdata.value):08X}"
    )
    await RisingEdge(dut.clk)
    dut.b_we.value = 0

    # Back-to-back zero-bubble pipelined reads across distinct addresses (when depth >= 2)
    if depth >= 2:
        addrs = _sample_addrs(depth)
        vals = [(0x3000_0000 + i * 0x10101 + a) & 0xFFFFFFFF for i, a in enumerate(addrs)]
        for addr, val in zip(addrs, vals):
            await _write_a(dut, addr, val, be=0xF)

        dut.a_we.value = 0
        dut.b_we.value = 0
        await FallingEdge(dut.clk)
        # Drive addr[0] before edge 0; on each subsequent falling edge, verify
        # previous read result and drive next address on consecutive clock cycles.
        dut.a_addr.value = addrs[0]
        dut.b_addr.value = addrs[-1]
        for idx in range(len(addrs)):
            await RisingEdge(dut.clk)
            await FallingEdge(dut.clk)
            exp_a = vals[idx]
            exp_b = vals[len(addrs) - 1 - idx]
            got_a = int(dut.a_rdata.value)
            got_b = int(dut.b_rdata.value)
            assert got_a == exp_a, (
                f"Pipelined Port A read idx={idx} addr={addrs[idx]}: "
                f"got 0x{got_a:08X}, expected 0x{exp_a:08X}"
            )
            assert got_b == exp_b, (
                f"Pipelined Port B read idx={idx} addr={addrs[len(addrs) - 1 - idx]}: "
                f"got 0x{got_b:08X}, expected 0x{exp_b:08X}"
            )
            if idx + 1 < len(addrs):
                dut.a_addr.value = addrs[idx + 1]
                dut.b_addr.value = addrs[len(addrs) - 2 - idx]


@cocotb.test()
async def test_concurrent_different_address_ops(dut) -> None:
    """Verify simultaneous W/W, A-W/B-R, and A-R/B-W on distinct addresses."""
    depth = _get_depth()
    if depth < 2:
        # Single-word RAM has no distinct pair of addresses; verify basic read/write still works.
        await _init_dut(dut)
        await _write_a(dut, 0, 0x1357_2468, be=0xF)
        assert await _read_b(dut, 0) == 0x1357_2468
        return

    await _init_dut(dut)
    addr_lo = 0
    addr_hi = depth - 1

    # 1. Simultaneous write on both ports to different addresses
    dut.a_addr.value = addr_lo
    dut.a_wdata.value = 0x1111_AAAA
    dut.a_byteena.value = 0xF
    dut.a_we.value = 1
    dut.b_addr.value = addr_hi
    dut.b_wdata.value = 0x2222_BBBB
    dut.b_we.value = 1
    await RisingEdge(dut.clk)
    dut.a_we.value = 0
    dut.b_we.value = 0
    await RisingEdge(dut.clk)

    assert await _read_b(dut, addr_lo) == 0x1111_AAAA
    await RisingEdge(dut.clk)
    assert await _read_a(dut, addr_hi) == 0x2222_BBBB
    await RisingEdge(dut.clk)

    # 2. Port A writes addr_lo (partial BE) while Port B reads addr_hi
    dut.a_addr.value = addr_lo
    dut.a_wdata.value = 0x00FF_0055
    dut.a_byteena.value = 0b0101
    dut.a_we.value = 1
    dut.b_addr.value = addr_hi
    dut.b_we.value = 0
    await RisingEdge(dut.clk)
    await ReadOnly()
    assert int(dut.b_rdata.value) == 0x2222_BBBB
    await RisingEdge(dut.clk)
    dut.a_we.value = 0

    expected_lo = _apply_be(0x1111_AAAA, 0x00FF_0055, 0b0101)
    assert await _read_b(dut, addr_lo) == expected_lo
    await RisingEdge(dut.clk)

    # 3. Port A reads addr_lo while Port B writes addr_hi
    dut.a_addr.value = addr_lo
    dut.a_we.value = 0
    dut.b_addr.value = addr_hi
    dut.b_wdata.value = 0x9988_7766
    dut.b_we.value = 1
    await RisingEdge(dut.clk)
    await ReadOnly()
    assert int(dut.a_rdata.value) == expected_lo
    await RisingEdge(dut.clk)
    dut.b_we.value = 0

    assert await _read_a(dut, addr_hi) == 0x9988_7766
