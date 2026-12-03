"""Deterministic cocotb testbenches for Corsair-generated mixed CSR+RAM Avalon-MM VHDL."""

from __future__ import annotations

import os
from collections import deque

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, Timer

from amm_bfm import (
    AvalonMMMaster,
    AvalonMMProtocolMonitor,
    FabricRamPort,
    apply_be,
    assert_no_spurious_rvalid,
    drive_reset,
    is_async_reset,
    reset_active_level,
)

# ---------------------------------------------------------------------------
# Mixed-interleaved topology constants
# ---------------------------------------------------------------------------
MIXED_CTRL_ADDR = 0x0000
MIXED_FIFO_ADDR = 0x0004
MIXED_SAMPLE_BASE = 0x1000
MIXED_SAMPLE_DEPTH = 1024
MIXED_STATUS_ADDR = 0x2000
MIXED_CONFIG_BASE = 0x3000
MIXED_CONFIG_DEPTH = 256
MIXED_READ_FILLER = 0xBAD0CAFE

MIXED_CTRL_RESET = (0x123456 << 8) | (1 << 4) | 0
MIXED_CTRL_MASK = 0xFFFFFF31  # DATA[31:8] | MODE[5:4] | ENABLE[0]

# ---------------------------------------------------------------------------
# Adjacent & unaligned-base topology constants
# ---------------------------------------------------------------------------
ADJ_CTRL_ADDR = 0x0000
ADJ_ODD_BASE = 0x0004
ADJ_ODD_DEPTH = 300  # 0x0004..0x04B3 (last word 0x04B0)
ADJ_TINY_BASE = 0x04B4
ADJ_TINY_DEPTH = 1  # 0x04B4..0x04B7
ADJ_STATUS_ADDR = 0x04B8
ADJ_READ_FILLER = 0xDEADBEEF

# ---------------------------------------------------------------------------
# RAM-only topology constants
# ---------------------------------------------------------------------------
RAM_ONLY_TINY_BASE = 0x0000
RAM_ONLY_ODD_BASE = 0x0004
RAM_ONLY_ODD_DEPTH = 300
RAM_ONLY_READ_FILLER = 0xFEED1234


def _reset_mode() -> str:
    return os.environ.get("CORSAIR_RESET_MODE", "sync_pos")


def _sample_words(depth: int) -> list[int]:
    if depth == 1:
        return [0]
    candidates = [0, 1, 2, depth // 2 - 1, depth // 2, depth - 2, depth - 1]
    return sorted({i for i in candidates if 0 <= i < depth})


async def _init_mixed(dut):
    """Initialize clock, reset, BFM, Port B helpers, and protocol monitor for mixed_interleaved."""
    rst_mode = _reset_mode()
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    amm = AvalonMMMaster(dut)
    sample_b = FabricRamPort(dut, "SAMPLE_RAM")
    config_b = FabricRamPort(dut, "CONFIG_RAM")

    def _idle() -> None:
        amm.idle()
        sample_b.idle()
        config_b.idle()
        dut.csr_status_ready_in.value = 1
        dut.csr_status_err_set.value = 0
        dut.csr_fifo_data_rvalid.value = 0
        dut.csr_fifo_data_in.value = 0
        dut.csr_fifo_data_wready.value = 1

    await drive_reset(dut, rst_mode, cycles=3, idle_cb=_idle)
    monitor = AvalonMMProtocolMonitor(dut, reset_mode=rst_mode, max_outstanding_reads=1)
    monitor.start()
    return amm, sample_b, config_b, monitor, rst_mode


async def _init_adj(dut):
    """Initialize clock, reset, BFM, Port B helpers, and monitor for adjacent_and_unaligned_base."""
    rst_mode = _reset_mode()
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    amm = AvalonMMMaster(dut)
    odd_b = FabricRamPort(dut, "ODD_RAM")
    tiny_b = FabricRamPort(dut, "TINY_RAM")

    def _idle() -> None:
        amm.idle()
        odd_b.idle()
        tiny_b.idle()
        dut.csr_status_ok_in.value = 1

    await drive_reset(dut, rst_mode, cycles=3, idle_cb=_idle)
    monitor = AvalonMMProtocolMonitor(dut, reset_mode=rst_mode, max_outstanding_reads=1)
    monitor.start()
    return amm, odd_b, tiny_b, monitor


def _start_fifo_responder(dut, rst_mode: str, read_queue: deque[tuple[int, int]], captured_writes: list[int]):
    """Spawn a configurable FIFO responder for CSR FIFO (hardware='q')."""
    active_rst = reset_active_level(rst_mode)

    async def _run() -> None:
        pending_delay = 0
        pending_val = 0
        while True:
            await RisingEdge(dut.clk)
            if int(dut.rst.value) == active_rst:
                dut.csr_fifo_data_rvalid.value = 0
                pending_delay = 0
                continue

            if int(dut.csr_fifo_data_wen.value) == 1 and int(dut.csr_fifo_data_wready.value) == 1:
                captured_writes.append(int(dut.csr_fifo_data_out.value))

            if pending_delay > 0:
                pending_delay -= 1
                if pending_delay == 0:
                    dut.csr_fifo_data_in.value = pending_val
                    dut.csr_fifo_data_rvalid.value = 1
                else:
                    dut.csr_fifo_data_rvalid.value = 0
            else:
                dut.csr_fifo_data_rvalid.value = 0
                if int(dut.csr_fifo_data_ren.value) == 1 and read_queue:
                    pending_val, delay = read_queue.popleft()
                    if delay <= 1:
                        dut.csr_fifo_data_in.value = pending_val
                        dut.csr_fifo_data_rvalid.value = 1
                    else:
                        pending_delay = delay - 1

    return cocotb.start_soon(_run())


# ===========================================================================
# Topology A: mixed_interleaved deterministic tests
# ===========================================================================


@cocotb.test()
async def test_mixed_power_up_and_sw_boundaries(dut) -> None:
    """Verify power-up zero-init, CSR defaults, and SW (Port A) R/W at RAM boundaries."""
    amm, sample_b, config_b, monitor, _ = await _init_mixed(dut)
    try:
        await assert_no_spurious_rvalid(dut, cycles=4)

        # CSR reset default
        ctrl, lat = await amm.read(MIXED_CTRL_ADDR)
        assert lat == 1
        assert ctrl == MIXED_CTRL_RESET, f"CTRL=0x{ctrl:08X} != 0x{MIXED_CTRL_RESET:08X}"

        # Power-up zero-initialization check on both RAMs from both ports
        for idx in _sample_words(MIXED_SAMPLE_DEPTH):
            val_a, lat = await amm.read(MIXED_SAMPLE_BASE + 4 * idx)
            assert lat == 1
            assert val_a == 0, f"SAMPLE_RAM[{idx}] Port A init != 0 (0x{val_a:08X})"
            assert await sample_b.read(idx) == 0

        for idx in _sample_words(MIXED_CONFIG_DEPTH):
            val_a, lat = await amm.read(MIXED_CONFIG_BASE + 4 * idx)
            assert lat == 1
            assert val_a == 0, f"CONFIG_RAM[{idx}] Port A init != 0 (0x{val_a:08X})"
            assert await config_b.read(idx) == 0

        # SW R/W boundaries across both RAMs (checking no cross-RAM aliasing)
        sample_expected = {
            idx: (0xA100_0000 | (idx * 0x0013_0007 + 0x5A)) & 0xFFFFFFFF
            for idx in _sample_words(MIXED_SAMPLE_DEPTH)
        }
        config_expected = {
            idx: (0xC200_0000 | (idx * 0x0017_000B + 0xA5)) & 0xFFFFFFFF
            for idx in _sample_words(MIXED_CONFIG_DEPTH)
        }

        for idx, val in sample_expected.items():
            assert await amm.write(MIXED_SAMPLE_BASE + 4 * idx, val) == 0
        for idx, val in config_expected.items():
            assert await amm.write(MIXED_CONFIG_BASE + 4 * idx, val) == 0

        for idx, exp in sample_expected.items():
            got, lat = await amm.read(MIXED_SAMPLE_BASE + 4 * idx)
            assert lat == 1
            assert got == exp, f"SAMPLE_RAM[{idx}]: got 0x{got:08X}, expected 0x{exp:08X}"
        for idx, exp in config_expected.items():
            got, lat = await amm.read(MIXED_CONFIG_BASE + 4 * idx)
            assert lat == 1
            assert got == exp, f"CONFIG_RAM[{idx}]: got 0x{got:08X}, expected 0x{exp:08X}"

        monitor.check()
    finally:
        monitor.stop()


@cocotb.test()
async def test_mixed_fabric_rw_and_cross_port_coherence(dut) -> None:
    """Verify Fabric (Port B) R/W, pipelined 1-cycle latency, and A<->B coherence."""
    amm, sample_b, config_b, monitor, _ = await _init_mixed(dut)
    try:
        s_words = _sample_words(MIXED_SAMPLE_DEPTH)
        c_words = _sample_words(MIXED_CONFIG_DEPTH)

        # Fabric writes -> pipelined Fabric reads AND SW reads
        s_vals = [(0x5100_0000 ^ (i * 0x10203) ^ w) & 0xFFFFFFFF for i, w in enumerate(s_words)]
        c_vals = [(0x6200_0000 ^ (i * 0x30201) ^ w) & 0xFFFFFFFF for i, w in enumerate(c_words)]

        for w, v in zip(s_words, s_vals):
            await sample_b.write(w, v)
        for w, v in zip(c_words, c_vals):
            await config_b.write(w, v)

        assert await sample_b.read_pipelined(s_words) == s_vals
        assert await config_b.read_pipelined(c_words) == c_vals

        for w, exp in zip(s_words, s_vals):
            got, lat = await amm.read(MIXED_SAMPLE_BASE + 4 * w)
            assert lat == 1
            assert got == exp, f"B->A SAMPLE_RAM[{w}]: got 0x{got:08X}, expected 0x{exp:08X}"
        for w, exp in zip(c_words, c_vals):
            got, lat = await amm.read(MIXED_CONFIG_BASE + 4 * w)
            assert lat == 1
            assert got == exp, f"B->A CONFIG_RAM[{w}]: got 0x{got:08X}, expected 0x{exp:08X}"

        # SW writes -> Fabric reads
        for i, w in enumerate(s_words):
            val = (0xF00D_0000 + i * 0x1111 + w) & 0xFFFFFFFF
            await amm.write(MIXED_SAMPLE_BASE + 4 * w, val)
            assert await sample_b.read(w) == val
        for i, w in enumerate(c_words):
            val = (0xBEEF_0000 + i * 0x2222 + w) & 0xFFFFFFFF
            await amm.write(MIXED_CONFIG_BASE + 4 * w, val)
            assert await config_b.read(w) == val

        monitor.check()
    finally:
        monitor.stop()


@cocotb.test()
async def test_mixed_all_16_byte_enables(dut) -> None:
    """Verify all 16 Avalon-MM byteenable patterns (0x0..0xF) on both RAMs and CSR."""
    amm, sample_b, config_b, monitor, _ = await _init_mixed(dut)
    try:
        for base, port_b, tag in [
            (MIXED_SAMPLE_BASE, sample_b, "SAMPLE_RAM"),
            (MIXED_CONFIG_BASE, config_b, "CONFIG_RAM"),
        ]:
            for be in range(16):
                word_idx = be + 16
                base_val = (0xA1B2_C3D4 ^ (be * 0x0503_0709)) & 0xFFFFFFFF
                new_val = (0x1234_5678 ^ (be * 0x1111_1111)) & 0xFFFFFFFF
                expected = apply_be(base_val, new_val, be)

                await port_b.write(word_idx, base_val)
                assert await amm.write(base + 4 * word_idx, new_val, be=be) == 0

                got_a, lat = await amm.read(base + 4 * word_idx)
                assert lat == 1
                got_b = await port_b.read(word_idx)
                assert got_a == expected, (
                    f"{tag} be=0x{be:X} Port A: got 0x{got_a:08X}, expected 0x{expected:08X}"
                )
                assert got_b == expected, (
                    f"{tag} be=0x{be:X} Port B: got 0x{got_b:08X}, expected 0x{expected:08X}"
                )

        # Also check all 16 byte enables on CTRL CSR
        cur = 0xCAFE_BC31 & MIXED_CTRL_MASK
        await amm.write(MIXED_CTRL_ADDR, cur, be=0xF)
        for be in range(16):
            new_val = (0x1357_9BDF ^ (be * 0x0F0F_0F0F)) & 0xFFFFFFFF
            await amm.write(MIXED_CTRL_ADDR, new_val, be=be)
            cur = apply_be(cur, new_val & MIXED_CTRL_MASK, be) & MIXED_CTRL_MASK
            got = await amm.read_data(MIXED_CTRL_ADDR)
            assert got == cur, f"CTRL be=0x{be:X}: got 0x{got:08X}, expected 0x{cur:08X}"

        monitor.check()
    finally:
        monitor.stop()


@cocotb.test()
async def test_mixed_concurrent_and_simultaneous_reads(dut) -> None:
    """Verify simultaneous same-address reads and concurrent different-address A/B ops."""
    amm, sample_b, config_b, monitor, _ = await _init_mixed(dut)
    try:
        # 1. Simultaneous same-address reads on SAMPLE_RAM and CONFIG_RAM
        for base, port_b, idx, val in [
            (MIXED_SAMPLE_BASE, sample_b, 0, 0x1122_3344),
            (MIXED_SAMPLE_BASE, sample_b, 1023, 0x5566_7788),
            (MIXED_CONFIG_BASE, config_b, 0, 0x99AA_BBCC),
            (MIXED_CONFIG_BASE, config_b, 255, 0xDDEE_FF01),
        ]:
            await amm.write(base + 4 * idx, val)
            await RisingEdge(dut.clk)

            # Drive Port A read and Port B read for the exact same rising edge
            dut.address.value = base + 4 * idx
            dut.read.value = 1
            dut.write.value = 0
            port_b.drive_read(idx)
            await RisingEdge(dut.clk)
            assert int(dut.waitrequest.value) == 0
            dut.read.value = 0

            # 1 cycle later (at Timer 1ns after sampling edge for Port B, and at next RisingEdge for Port A)
            await Timer(1, unit="ns")
            got_b = int(port_b.rdata.value)
            await RisingEdge(dut.clk)
            assert int(dut.readdatavalid.value) == 1
            got_a = int(dut.readdata.value)

            assert got_a == val, f"Simultaneous read Port A mismatch: 0x{got_a:08X} != 0x{val:08X}"
            assert got_b == val, f"Simultaneous read Port B mismatch: 0x{got_b:08X} != 0x{val:08X}"

        # 2. Simultaneous Port A write + Port B write to different addresses in SAMPLE_RAM
        dut.address.value = MIXED_SAMPLE_BASE + 4 * 10
        dut.writedata.value = 0xAAAA_1010
        dut.byteenable.value = 0xF
        dut.write.value = 1
        dut.read.value = 0
        sample_b.drive_write(20, 0xBBBB_2020)
        await RisingEdge(dut.clk)
        assert int(dut.waitrequest.value) == 0
        dut.write.value = 0
        sample_b.we.value = 0
        await RisingEdge(dut.clk)

        assert await sample_b.read(10) == 0xAAAA_1010
        assert await amm.read_data(MIXED_SAMPLE_BASE + 4 * 20) == 0xBBBB_2020

        # 3. Simultaneous Port A partial-BE write (word 10) + Port B read (word 20)
        dut.address.value = MIXED_SAMPLE_BASE + 4 * 10
        dut.writedata.value = 0x00CC_00DD
        dut.byteenable.value = 0b0101
        dut.write.value = 1
        dut.read.value = 0
        sample_b.drive_read(20)
        await RisingEdge(dut.clk)
        assert int(dut.waitrequest.value) == 0
        dut.write.value = 0
        await Timer(1, unit="ns")
        assert int(sample_b.rdata.value) == 0xBBBB_2020
        exp10 = apply_be(0xAAAA_1010, 0x00CC_00DD, 0b0101)
        assert await sample_b.read(10) == exp10

        # 4. Simultaneous Port A read (word 10) + Port B write (word 20)
        dut.address.value = MIXED_SAMPLE_BASE + 4 * 10
        dut.read.value = 1
        dut.write.value = 0
        sample_b.drive_write(20, 0x7777_8888)
        await RisingEdge(dut.clk)
        assert int(dut.waitrequest.value) == 0
        dut.read.value = 0
        sample_b.we.value = 0
        await RisingEdge(dut.clk)
        assert int(dut.readdatavalid.value) == 1
        assert int(dut.readdata.value) == exp10
        assert await amm.read_data(MIXED_SAMPLE_BASE + 4 * 20) == 0x7777_8888

        # 5. Cross-RAM concurrency: Port A reads SAMPLE_RAM[10] while Port B writes CONFIG_RAM[5]
        dut.address.value = MIXED_SAMPLE_BASE + 4 * 10
        dut.read.value = 1
        dut.write.value = 0
        config_b.drive_write(5, 0xFACE_B00C)
        await RisingEdge(dut.clk)
        assert int(dut.waitrequest.value) == 0
        dut.read.value = 0
        config_b.we.value = 0
        await RisingEdge(dut.clk)
        assert int(dut.readdatavalid.value) == 1
        assert int(dut.readdata.value) == exp10
        assert await amm.read_data(MIXED_CONFIG_BASE + 4 * 5) == 0xFACE_B00C

        monitor.check()
    finally:
        monitor.stop()


@cocotb.test()
async def test_mixed_unmapped_and_unaligned_accesses(dut) -> None:
    """Verify unmapped gaps and non-word-aligned addresses return read_filler without corruption."""
    amm, sample_b, config_b, monitor, _ = await _init_mixed(dut)
    try:
        # Seed known values at CSR and RAM boundary words
        ctrl_val = 0x5A5A_5A11 & MIXED_CTRL_MASK
        await amm.write(MIXED_CTRL_ADDR, ctrl_val)
        await amm.write(MIXED_SAMPLE_BASE + 0, 0x1111_0000)
        await amm.write(MIXED_SAMPLE_BASE + 4 * 1023, 0x1111_FFFF)
        await amm.write(MIXED_CONFIG_BASE + 0, 0x2222_0000)
        await amm.write(MIXED_CONFIG_BASE + 4 * 255, 0x2222_FFFF)

        unmapped_and_unaligned = [
            0x0008,  # gap after FIFO
            0x0FFC,  # 1 word before SAMPLE_RAM
            0x1001,  # unaligned inside SAMPLE_RAM[0]
            0x1002,
            0x1003,
            0x1FFD,  # unaligned inside SAMPLE_RAM[1023]
            0x2004,  # gap after STATUS
            0x2FFC,  # 1 word before CONFIG_RAM
            0x3001,  # unaligned inside CONFIG_RAM[0]
            0x3002,
            0x3003,
            0x3400,  # 1 word after CONFIG_RAM
            0x3FFC,  # top of 14-bit space
        ]

        # Reads must all return MIXED_READ_FILLER in 1 cycle
        for addr in unmapped_and_unaligned:
            val, lat = await amm.read(addr)
            assert lat == 1, f"Unmapped/unaligned read at 0x{addr:04X} latency={lat} != 1"
            assert val == MIXED_READ_FILLER, (
                f"Addr 0x{addr:04X}: got 0x{val:08X}, expected read_filler 0x{MIXED_READ_FILLER:08X}"
            )

        # Writes to all unmapped/unaligned addresses must complete cleanly without side effects
        for addr in unmapped_and_unaligned:
            assert await amm.write(addr, 0xDEAD_BEEF, be=0xF) == 0

        # Confirm zero corruption on CSR and RAMs
        assert await amm.read_data(MIXED_CTRL_ADDR) == ctrl_val
        assert await amm.read_data(MIXED_SAMPLE_BASE + 0) == 0x1111_0000
        assert await sample_b.read(0) == 0x1111_0000
        assert await amm.read_data(MIXED_SAMPLE_BASE + 4 * 1023) == 0x1111_FFFF
        assert await sample_b.read(1023) == 0x1111_FFFF
        assert await amm.read_data(MIXED_CONFIG_BASE + 0) == 0x2222_0000
        assert await config_b.read(0) == 0x2222_0000
        assert await amm.read_data(MIXED_CONFIG_BASE + 4 * 255) == 0x2222_FFFF
        assert await config_b.read(255) == 0x2222_FFFF

        monitor.check()
    finally:
        monitor.stop()


@cocotb.test()
async def test_mixed_back_to_back_and_interleaved_csr_ram_fifo(dut) -> None:
    """Verify Section 8.1/8.2/8.3 timing, back-to-back ROC, and interleaved FIFO accesses."""
    amm, sample_b, config_b, monitor, rst_mode = await _init_mixed(dut)
    captured_fifo_writes: list[int] = []
    fifo_read_q: deque[tuple[int, int]] = deque([(0x55AA, 1), (0x1234, 4), (0x9876, 2)])
    fifo_task = _start_fifo_responder(dut, rst_mode, fifo_read_q, captured_fifo_writes)
    try:
        # --- Section 8.1: Back-to-back 0-wait-state RAM writes ---
        await amm.write(MIXED_SAMPLE_BASE + 4, 0x1122_3344, be=0xF)
        burst_ops = [
            (MIXED_SAMPLE_BASE + 0, 0xAAAA_0001, 0xF),
            (MIXED_SAMPLE_BASE + 4, 0x00FF_00EE, 0b0101),
            (MIXED_CONFIG_BASE + 0, 0xCCCC_0002, 0xF),
            (MIXED_SAMPLE_BASE + 8, 0xAAAA_0003, 0xF),
            (MIXED_CONFIG_BASE + 4, 0xCCCC_0004, 0xF),
        ]
        waits = await amm.write_burst(burst_ops)
        assert waits == [0, 0, 0, 0, 0], f"Expected 0-wait back-to-back RAM writes, got {waits}"
        assert await sample_b.read(0) == 0xAAAA_0001
        assert await sample_b.read(1) == apply_be(0x1122_3344, 0x00FF_00EE, 0b0101)
        assert await sample_b.read(2) == 0xAAAA_0003
        assert await config_b.read(0) == 0xCCCC_0002
        assert await config_b.read(1) == 0xCCCC_0004

        # --- Section 8.2: RAM read immediately followed by RAM write (1 wait state, single write) ---
        rdata, rlat, wwaits = await amm.read_then_write_back_to_back(
            MIXED_SAMPLE_BASE + 0,
            MIXED_SAMPLE_BASE + 8,
            0xDEAD_C0DE,
            0xF,
        )
        assert rdata == 0xAAAA_0001
        assert rlat == 1
        assert wwaits == 1, f"Expected 1 wait cycle on write after RAM read, got {wwaits}"
        assert await sample_b.read(2) == 0xDEAD_C0DE

        # Single-write guarantee across wait state using FIFO write counter
        rdata, rlat, wwaits = await amm.read_then_write_back_to_back(
            MIXED_CONFIG_BASE + 0,
            MIXED_FIFO_ADDR,
            0x0000_7777,
            0xF,
        )
        assert rdata == 0xCCCC_0002
        assert rlat == 1
        assert wwaits == 1
        await Timer(1, unit="ns")
        assert captured_fifo_writes == [0x7777], (
            f"Expected exactly 1 FIFO write across wait state, got {captured_fifo_writes}"
        )

        # --- Section 8.3: Alternating back-to-back reads (SAMPLE -> CTRL -> CONFIG -> Unmapped) ---
        ctrl_val = 0xAB12_3421 & MIXED_CTRL_MASK
        await amm.write(MIXED_CTRL_ADDR, ctrl_val)
        await amm.write(MIXED_SAMPLE_BASE + 4 * 1023, 0x1023_F00D)
        await amm.write(MIXED_CONFIG_BASE + 4 * 255, 0x0255_CAFE)

        seq = [
            (MIXED_SAMPLE_BASE + 0, 0xAAAA_0001),
            (MIXED_CTRL_ADDR, ctrl_val),
            (MIXED_CONFIG_BASE + 0, 0xCCCC_0002),
            (0x2FFC, MIXED_READ_FILLER),
            (MIXED_SAMPLE_BASE + 4 * 1023, 0x1023_F00D),
            (MIXED_CONFIG_BASE + 4 * 255, 0x0255_CAFE),
        ]
        results = await amm.read_sequence_back_to_back([a for a, _ in seq])
        for idx, ((addr, exp), (got, lat, cwait)) in enumerate(zip(seq, results)):
            assert got == exp, f"Back-to-back read[{idx}] @0x{addr:04X}: 0x{got:08X} != 0x{exp:08X}"
            assert lat == 1, f"Back-to-back read[{idx}] @0x{addr:04X}: latency={lat} != 1"
            expected_wait = 0 if idx == 0 else 1
            assert cwait == expected_wait, (
                f"Back-to-back read[{idx}] @0x{addr:04X}: cmd_wait={cwait} != {expected_wait}"
            )

        # --- Back-to-back ROC (STATUS) reads verifying csr_status_ren_ff <= ren and (not rvalid) ---
        dut.csr_status_ready_in.value = 1
        dut.csr_status_err_set.value = 1
        await RisingEdge(dut.clk)
        dut.csr_status_err_set.value = 0
        await RisingEdge(dut.clk)

        roc_results = await amm.read_sequence_back_to_back([MIXED_STATUS_ADDR, MIXED_STATUS_ADDR])
        assert roc_results[0][0] == 0x3 and roc_results[0][1] == 1
        assert roc_results[1][0] == 0x1 and roc_results[1][1] == 1

        # --- Interleaved FIFO backpressure write + variable-latency FIFO reads with RAMs ---
        dut.csr_fifo_data_wready.value = 0

        async def _release_wready() -> None:
            for _ in range(3):
                await RisingEdge(dut.clk)
            dut.csr_fifo_data_wready.value = 1

        cocotb.start_soon(_release_wready())
        fifo_waits = await amm.write(MIXED_FIFO_ADDR, 0x0000_4321)
        assert fifo_waits == 3
        # Immediately follow with a 0-wait RAM write
        assert await amm.write(MIXED_SAMPLE_BASE + 12, 0xCAFE_0012) == 0
        await Timer(1, unit="ns")
        assert captured_fifo_writes == [0x7777, 0x4321]

        # 1-cycle FIFO read -> RAM read -> 4-cycle FIFO read -> RAM write -> 2-cycle FIFO read
        f1, lat1 = await amm.read(MIXED_FIFO_ADDR)
        assert f1 == 0x55AA and lat1 == 2, f"FIFO read 1: val=0x{f1:X}, lat={lat1}"
        r_ram, r_lat = await amm.read(MIXED_SAMPLE_BASE + 12)
        assert r_ram == 0xCAFE_0012 and r_lat == 1

        f2, lat2 = await amm.read(MIXED_FIFO_ADDR)
        assert f2 == 0x1234 and lat2 == 5, f"FIFO read 2: val=0x{f2:X}, lat={lat2}"
        assert await amm.write(MIXED_CONFIG_BASE + 12, 0xBEEF_0012) == 0

        f3, lat3 = await amm.read(MIXED_FIFO_ADDR)
        assert f3 == 0x9876 and lat3 == 3, f"FIFO read 3: val=0x{f3:X}, lat={lat3}"
        assert await amm.read_data(MIXED_CONFIG_BASE + 12) == 0xBEEF_0012

        monitor.check()
    finally:
        fifo_task.cancel()
        monitor.stop()


@cocotb.test()
async def test_mixed_address_change_after_read_accept(dut) -> None:
    """Verify address changes on the cycle immediately after read acceptance do not corrupt data."""
    amm, _, _, monitor, rst_mode = await _init_mixed(dut)
    captured_fifo_writes: list[int] = []
    fifo_read_q: deque[tuple[int, int]] = deque([(0xACED, 4)])
    fifo_task = _start_fifo_responder(dut, rst_mode, fifo_read_q, captured_fifo_writes)
    try:
        ctrl_val = 0x7788_9911 & MIXED_CTRL_MASK
        await amm.write(MIXED_CTRL_ADDR, ctrl_val)
        await amm.write(MIXED_SAMPLE_BASE + 4 * 5, 0x5050_5050)
        await amm.write(MIXED_CONFIG_BASE + 4 * 7, 0x7070_7070)

        # RAM 0 read, address immediately switched to RAM 1
        got, lat = await amm.read(
            MIXED_SAMPLE_BASE + 4 * 5,
            change_addr_after_accept=MIXED_CONFIG_BASE + 4 * 7,
        )
        assert lat == 1 and got == 0x5050_5050

        # RAM 1 read, address immediately switched to RAM 0
        got, lat = await amm.read(
            MIXED_CONFIG_BASE + 4 * 7,
            change_addr_after_accept=MIXED_SAMPLE_BASE + 4 * 5,
        )
        assert lat == 1 and got == 0x7070_7070

        # CSR read, address immediately switched to RAM 0
        got, lat = await amm.read(
            MIXED_CTRL_ADDR,
            change_addr_after_accept=MIXED_SAMPLE_BASE + 4 * 5,
        )
        assert lat == 1 and got == ctrl_val

        # Unmapped read, address immediately switched to RAM 0
        got, lat = await amm.read(
            0x0FFC,
            change_addr_after_accept=MIXED_SAMPLE_BASE + 4 * 5,
        )
        assert lat == 1 and got == MIXED_READ_FILLER

        # Multi-cycle FIFO read, address mutated on EVERY cycle while waiting for rvalid
        got, lat = await amm.read(
            MIXED_FIFO_ADDR,
            change_addr_after_accept=[
                MIXED_SAMPLE_BASE + 4 * 5,
                MIXED_CONFIG_BASE + 4 * 7,
                MIXED_CTRL_ADDR,
                0x0FFC,
                MIXED_SAMPLE_BASE,
            ],
        )
        assert lat == 5 and got == 0xACED, f"Multi-cycle FIFO read: got 0x{got:X}, lat={lat}"

        monitor.check()
    finally:
        fifo_task.cancel()
        monitor.stop()


# ===========================================================================
# Topology B: adjacent_and_unaligned_base deterministic tests
# ===========================================================================


@cocotb.test()
async def test_adj_boundaries_and_non_pow2_oob(dut) -> None:
    """Verify non-size-aligned base, depth=300 non-power-of-two OOB, and depth=1 adjacent boundaries."""
    amm, odd_b, tiny_b, monitor = await _init_adj(dut)
    try:
        # Write boundary words across all 4 adjacent entries
        await amm.write(ADJ_CTRL_ADDR, 0x1)
        odd_patterns = {
            0: 0x0DD0_0000,
            1: 0x0DD0_0001,
            150: 0x0DD0_0096,
            298: 0x0DD0_012A,
            299: 0x0DD0_012B,
        }
        for idx, val in odd_patterns.items():
            assert await amm.write(ADJ_ODD_BASE + 4 * idx, val) == 0
        assert await amm.write(ADJ_TINY_BASE, 0x7100_0001) == 0

        # Confirm exact word mapping on both Port A and Port B
        assert await amm.read_data(ADJ_CTRL_ADDR) == 0x1
        for idx, exp in odd_patterns.items():
            got_a, lat = await amm.read(ADJ_ODD_BASE + 4 * idx)
            assert lat == 1 and got_a == exp
            assert await odd_b.read(idx) == exp

        got_tiny, lat = await amm.read(ADJ_TINY_BASE)
        assert lat == 1 and got_tiny == 0x7100_0001
        assert await tiny_b.read(0) == 0x7100_0001
        assert await amm.read_data(ADJ_STATUS_ADDR) == 0x1

        # Non-power-of-two OOB addresses (inside 512-word shadow beyond ODD_RAM depth=300)
        oob_addrs = [
            0x04BC,  # immediately after STATUS
            0x04C0,
            0x0500,  # inside 512-word shadow
            0x0600,
            0x07FC,
            0x0800,
            0x0005,  # unaligned inside ODD_RAM[0]
            0x04B1,  # unaligned inside ODD_RAM[299]
            0x04B5,  # unaligned inside TINY_RAM[0]
        ]
        for addr in oob_addrs:
            got, lat = await amm.read(addr)
            assert lat == 1
            assert got == ADJ_READ_FILLER, (
                f"OOB/unaligned 0x{addr:04X}: got 0x{got:08X}, expected 0x{ADJ_READ_FILLER:08X}"
            )

        # Writes to OOB/unaligned addresses must NOT alias into ODD_RAM, TINY_RAM, or CSRs
        for addr in oob_addrs:
            assert await amm.write(addr, 0xBAD5_BAD5, be=0xF) == 0

        assert await amm.read_data(ADJ_CTRL_ADDR) == 0x1
        for idx, exp in odd_patterns.items():
            assert await amm.read_data(ADJ_ODD_BASE + 4 * idx) == exp
            assert await odd_b.read(idx) == exp
        assert await amm.read_data(ADJ_TINY_BASE) == 0x7100_0001
        assert await tiny_b.read(0) == 0x7100_0001

        monitor.check()
    finally:
        monitor.stop()


@cocotb.test()
async def test_adj_tiny_ram_and_odd_ram_coherence_and_be(dut) -> None:
    """Verify all 16 byte enables, cross-port coherence, and back-to-back reads on depth=1 & depth=300."""
    amm, odd_b, tiny_b, monitor = await _init_adj(dut)
    try:
        # All 16 byte enables on depth=1 TINY_RAM
        for be in range(16):
            base_val = (0xF1E2_D3C4 ^ (be * 0x0102_0304)) & 0xFFFFFFFF
            new_val = (0x89AB_CDEF ^ (be * 0x1010_1010)) & 0xFFFFFFFF
            expected = apply_be(base_val, new_val, be)
            await tiny_b.write(0, base_val)
            assert await amm.write(ADJ_TINY_BASE, new_val, be=be) == 0
            assert await amm.read_data(ADJ_TINY_BASE) == expected
            assert await tiny_b.read(0) == expected

        # Port B writes on ODD_RAM boundaries -> SW reads + simultaneous same-address read
        await odd_b.write(0, 0x3000_0000)
        await odd_b.write(299, 0x3000_0299)
        await tiny_b.write(0, 0x1111_2222)
        await amm.write(ADJ_CTRL_ADDR, 0x1)

        # Simultaneous same-address read on depth=1 TINY_RAM
        dut.address.value = ADJ_TINY_BASE
        dut.read.value = 1
        dut.write.value = 0
        tiny_b.drive_read(0)
        await RisingEdge(dut.clk)
        assert int(dut.waitrequest.value) == 0
        dut.read.value = 0
        await Timer(1, unit="ns")
        assert int(tiny_b.rdata.value) == 0x1111_2222
        await RisingEdge(dut.clk)
        assert int(dut.readdatavalid.value) == 1
        assert int(dut.readdata.value) == 0x1111_2222

        # Back-to-back alternating reads across all 4 adjacent regions + OOB
        seq = [
            (ADJ_CTRL_ADDR, 0x1),
            (ADJ_ODD_BASE + 0, 0x3000_0000),
            (ADJ_ODD_BASE + 4 * 299, 0x3000_0299),
            (ADJ_TINY_BASE, 0x1111_2222),
            (ADJ_STATUS_ADDR, 0x1),
            (0x04BC, ADJ_READ_FILLER),
        ]
        results = await amm.read_sequence_back_to_back([a for a, _ in seq])
        for (addr, exp), (got, lat, _) in zip(seq, results):
            assert lat == 1
            assert got == exp, f"Adj seq @0x{addr:04X}: got 0x{got:08X}, expected 0x{exp:08X}"

        monitor.check()
    finally:
        monitor.stop()


# ===========================================================================
# Topology C: ram_only and ram_only_addr_w2 deterministic tests
# ===========================================================================


@cocotb.test()
async def test_ram_only_sw_fabric_and_oob(dut) -> None:
    """Verify RAM-only entity (zero CSRs) supports SW, Fabric, byte enables, and OOB read_filler."""
    rst_mode = _reset_mode()
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    amm = AvalonMMMaster(dut)
    tiny_b = FabricRamPort(dut, "TINY_RAM")
    odd_b = FabricRamPort(dut, "ODD_RAM")

    def _idle() -> None:
        amm.idle()
        tiny_b.idle()
        odd_b.idle()

    await drive_reset(dut, rst_mode, cycles=3, idle_cb=_idle)
    monitor = AvalonMMProtocolMonitor(dut, reset_mode=rst_mode, max_outstanding_reads=1)
    monitor.start()
    try:
        assert await amm.write(RAM_ONLY_TINY_BASE, 0xAAAA_5555) == 0
        assert await amm.write(RAM_ONLY_ODD_BASE + 0, 0x0000_BEEF) == 0
        assert await amm.write(RAM_ONLY_ODD_BASE + 4 * 299, 0x0299_CAFE) == 0

        assert await tiny_b.read(0) == 0xAAAA_5555
        assert await odd_b.read(0) == 0x0000_BEEF
        assert await odd_b.read(299) == 0x0299_CAFE

        # OOB beyond depth=300 returns read_filler even with zero CSRs
        got, lat = await amm.read(RAM_ONLY_ODD_BASE + 4 * 300)
        assert lat == 1 and got == RAM_ONLY_READ_FILLER

        # Fabric write -> SW read
        await odd_b.write(123, 0x1234_ABCD)
        got, lat = await amm.read(RAM_ONLY_ODD_BASE + 4 * 123)
        assert lat == 1 and got == 0x1234_ABCD

        monitor.check()
    finally:
        monitor.stop()


@cocotb.test()
async def test_ram_only_addr_w2_ops(dut) -> None:
    """Verify minimum address_width=2 single-word RAM-only entity."""
    rst_mode = _reset_mode()
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    amm = AvalonMMMaster(dut)
    one_b = FabricRamPort(dut, "ONE_WORD")

    def _idle() -> None:
        amm.idle()
        one_b.idle()

    await drive_reset(dut, rst_mode, cycles=3, idle_cb=_idle)
    monitor = AvalonMMProtocolMonitor(dut, reset_mode=rst_mode, max_outstanding_reads=1)
    monitor.start()
    try:
        assert await amm.read_data(0x0) == 0

        for be in range(16):
            base_val = (0x1234_5678 ^ (be * 0x0101_0101)) & 0xFFFFFFFF
            new_val = (0xFEDC_BA98 ^ (be * 0x0305_070B)) & 0xFFFFFFFF
            expected = apply_be(base_val, new_val, be)
            await one_b.write(0, base_val)
            assert await amm.write(0x0, new_val, be=be) == 0
            assert await amm.read_data(0x0) == expected
            assert await one_b.read(0) == expected

        # Unaligned addresses (1, 2, 3) return read_filler and do not corrupt word 0
        await amm.write(0x0, 0xCAFE_1234)
        for bad_addr in (0x1, 0x2, 0x3):
            got, lat = await amm.read(bad_addr)
            assert lat == 1 and got == RAM_ONLY_READ_FILLER
            assert await amm.write(bad_addr, 0x0000_0000) == 0

        assert await amm.read_data(0x0) == 0xCAFE_1234
        assert await one_b.read(0) == 0xCAFE_1234

        monitor.check()
    finally:
        monitor.stop()


# ===========================================================================
# Reset Suite (parametrized across sync_pos, sync_neg, async_pos, async_neg)
# ===========================================================================


@cocotb.test()
async def test_rst_idle_and_ram_preservation(dut) -> None:
    """Verify idle reset clears CSRs, gates waitrequest/readdatavalid, and preserves RAM contents."""
    amm, sample_b, config_b, monitor, rst_mode = await _init_mixed(dut)
    active = reset_active_level(rst_mode)
    inactive = 1 - active
    try:
        # Populate CSR and both RAMs
        await amm.write(MIXED_CTRL_ADDR, 0x9988_7731 & MIXED_CTRL_MASK)
        await amm.write(MIXED_SAMPLE_BASE + 0, 0x1111_2222)
        await sample_b.write(500, 0x3333_4444)
        await amm.write(MIXED_CONFIG_BASE + 4 * 10, 0x5555_6666)
        await config_b.write(255, 0x7777_8888)

        # Assert runtime reset (mid-cycle for async modes to verify asynchronous response)
        if is_async_reset(rst_mode):
            await FallingEdge(dut.clk)
            dut.rst.value = active
            await Timer(1, unit="ns")
            assert int(dut.waitrequest.value) == 1
            assert int(dut.readdatavalid.value) == 0
            assert int(dut.csr_ctrl_enable_out.value) == 0
            assert int(dut.csr_ctrl_mode_out.value) == 1
        else:
            dut.rst.value = active

        # Hold reset for 3 cycles; Port B write during reset still succeeds (rst does not gate Port B)
        sample_b.drive_write(12, 0x9999_AAAA)
        for cycle in range(3):
            await RisingEdge(dut.clk)
            assert int(dut.waitrequest.value) == 1, f"waitrequest != 1 during reset cycle {cycle}"
            assert int(dut.readdatavalid.value) == 0, f"readdatavalid != 0 during reset cycle {cycle}"
            sample_b.we.value = 0

        # Release reset
        dut.rst.value = inactive
        await RisingEdge(dut.clk)
        await assert_no_spurious_rvalid(dut, cycles=4)

        # CSR reverted to reset default; all RAM contents preserved (including Port B write during reset)
        assert await amm.read_data(MIXED_CTRL_ADDR) == MIXED_CTRL_RESET
        assert await amm.read_data(MIXED_SAMPLE_BASE + 0) == 0x1111_2222
        assert await amm.read_data(MIXED_SAMPLE_BASE + 4 * 500) == 0x3333_4444
        assert await amm.read_data(MIXED_SAMPLE_BASE + 4 * 12) == 0x9999_AAAA
        assert await sample_b.read(500) == 0x3333_4444
        assert await amm.read_data(MIXED_CONFIG_BASE + 4 * 10) == 0x5555_6666
        assert await amm.read_data(MIXED_CONFIG_BASE + 4 * 255) == 0x7777_8888
        assert await config_b.read(255) == 0x7777_8888

        monitor.check()
    finally:
        monitor.stop()


@cocotb.test()
async def test_rst_mid_read(dut) -> None:
    """Verify asserting reset mid-RAM-read and mid-FIFO-read cleanly cancels pending reads."""
    amm, _, _, monitor, rst_mode = await _init_mixed(dut)
    active = reset_active_level(rst_mode)
    inactive = 1 - active
    try:
        # 1. Reset mid-RAM-read (right after read acceptance, when ram_rvalid_ff=1)
        await amm.write(MIXED_SAMPLE_BASE + 4 * 10, 0x1357_2468)

        dut.address.value = MIXED_SAMPLE_BASE + 4 * 10
        dut.read.value = 1
        dut.write.value = 0
        await RisingEdge(dut.clk)
        assert int(dut.waitrequest.value) == 0
        dut.read.value = 0

        # Immediately after the accepting edge, ram_rvalid_ff becomes 1; assert reset before next edge
        await Timer(1, unit="ns")
        assert int(dut.readdatavalid.value) == 1
        dut.rst.value = active
        await Timer(1, unit="ns")
        assert int(dut.readdatavalid.value) == 0, "readdatavalid must be gated to 0 during reset"
        assert int(dut.waitrequest.value) == 1, "waitrequest must be 1 during reset"

        for _ in range(2):
            await RisingEdge(dut.clk)
            assert int(dut.readdatavalid.value) == 0
            assert int(dut.waitrequest.value) == 1

        dut.rst.value = inactive
        await RisingEdge(dut.clk)
        await assert_no_spurious_rvalid(dut, cycles=4)

        # Bus cleanly serves a fresh read and RAM word is intact
        got, lat = await amm.read(MIXED_SAMPLE_BASE + 4 * 10)
        assert lat == 1 and got == 0x1357_2468

        # 2. Reset mid-FIFO-read (while waiting on stalled csr_fifo_data_rvalid=0)
        dut.csr_fifo_data_rvalid.value = 0
        dut.address.value = MIXED_FIFO_ADDR
        dut.read.value = 1
        dut.write.value = 0
        await RisingEdge(dut.clk)
        assert int(dut.waitrequest.value) == 0
        dut.read.value = 0

        # Stall for 2 cycles while FIFO has not responded
        for _ in range(2):
            await RisingEdge(dut.clk)
            assert int(dut.waitrequest.value) == 1
            assert int(dut.readdatavalid.value) == 0

        # Assert reset mid-stall
        dut.rst.value = active
        for _ in range(3):
            await RisingEdge(dut.clk)
            assert int(dut.waitrequest.value) == 1
            assert int(dut.readdatavalid.value) == 0

        dut.rst.value = inactive
        await RisingEdge(dut.clk)
        await assert_no_spurious_rvalid(dut, cycles=4)

        # Verify normal post-reset reads succeed
        got, lat = await amm.read(MIXED_SAMPLE_BASE + 4 * 10)
        assert lat == 1 and got == 0x1357_2468

        monitor.check()
    finally:
        monitor.stop()


@cocotb.test()
async def test_rst_write_during_reset_blocked(dut) -> None:
    """Verify Avalon-MM writes attempted while reset is active are blocked and preserve RAM."""
    amm, sample_b, config_b, monitor, rst_mode = await _init_mixed(dut)
    active = reset_active_level(rst_mode)
    inactive = 1 - active
    try:
        # Pre-populate RAMs and CSR
        await amm.write(MIXED_CTRL_ADDR, 0x0000_0031)
        await amm.write(MIXED_SAMPLE_BASE + 4 * 3, 0xAABB_CCDD)
        await amm.write(MIXED_CONFIG_BASE + 4 * 4, 0x1122_3344)

        # Assert reset and attempt writes to RAMs and CSR during reset
        dut.rst.value = active
        for addr, poison in [
            (MIXED_SAMPLE_BASE + 4 * 3, 0x5555_5555),
            (MIXED_CONFIG_BASE + 4 * 4, 0x6666_6666),
            (MIXED_CTRL_ADDR, 0xFFFF_FFFF),
        ]:
            dut.address.value = addr
            dut.writedata.value = poison
            dut.byteenable.value = 0xF
            dut.write.value = 1
            dut.read.value = 0
            await RisingEdge(dut.clk)
            assert int(dut.waitrequest.value) == 1
            assert int(dut.readdatavalid.value) == 0
            await RisingEdge(dut.clk)
            assert int(dut.waitrequest.value) == 1
            assert int(dut.readdatavalid.value) == 0

        # Deassert write before releasing reset
        amm.idle()
        await RisingEdge(dut.clk)
        dut.rst.value = inactive
        await RisingEdge(dut.clk)
        await assert_no_spurious_rvalid(dut, cycles=3)

        # Verify RAMs were NOT overwritten and CSR reset cleanly
        assert await amm.read_data(MIXED_SAMPLE_BASE + 4 * 3) == 0xAABB_CCDD
        assert await sample_b.read(3) == 0xAABB_CCDD
        assert await amm.read_data(MIXED_CONFIG_BASE + 4 * 4) == 0x1122_3344
        assert await config_b.read(4) == 0x1122_3344
        assert await amm.read_data(MIXED_CTRL_ADDR) == MIXED_CTRL_RESET

        # Confirm post-reset write succeeds normally
        assert await amm.write(MIXED_SAMPLE_BASE + 4 * 3, 0xCAFE_BABE) == 0
        assert await amm.read_data(MIXED_SAMPLE_BASE + 4 * 3) == 0xCAFE_BABE

        monitor.check()
    finally:
        monitor.stop()
