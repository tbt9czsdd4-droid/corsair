"""cocotb testbench for register-only Corsair Avalon-MM VHDL (no altera_mf)."""

from __future__ import annotations

import os
from collections import deque

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, Timer

from amm_bfm import (
    AvalonMMMaster,
    apply_be,
    assert_no_spurious_rvalid,
    drive_reset,
    reset_active_level,
)

ADDR_CTRL = 0x0000
ADDR_STATUS = 0x0004
ADDR_FIFO = 0x0008
ADDR_UNMAPPED = 0x001C

CTRL_RESET_VAL = (0x123456 << 8) | (1 << 4) | 0
CTRL_MASK = 0xFFFFFF31  # DATA[31:8] | MODE[5:4] | ENABLE[0]
READ_FILLER = 0xA5A55A5A


def _reset_mode() -> str:
    return os.environ.get("CORSAIR_RESET_MODE", "sync_pos")


async def _setup(dut) -> tuple[AvalonMMMaster, str]:
    rst_mode = _reset_mode()
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    amm = AvalonMMMaster(dut)

    def _idle() -> None:
        amm.idle()
        dut.csr_status_ready_in.value = 0
        dut.csr_status_err_set.value = 0
        dut.csr_fifo_data_rvalid.value = 0
        dut.csr_fifo_data_in.value = 0
        dut.csr_fifo_data_wready.value = 1

    await drive_reset(dut, rst_mode, cycles=3, idle_cb=_idle)
    return amm, rst_mode


@cocotb.test()
async def test_reset_no_spurious_rvalid_and_defaults(dut) -> None:
    """Verify fixed ren_int reset ('0') emits no spurious readdatavalid and defaults match."""
    amm, _ = await _setup(dut)

    # Immediately after reset release, readdatavalid must remain 0 (regression for ren_int reset bug)
    await assert_no_spurious_rvalid(dut, cycles=5)

    assert int(dut.csr_ctrl_enable_out.value) == 0
    assert int(dut.csr_ctrl_mode_out.value) == 1
    assert int(dut.csr_ctrl_data_out.value) == 0x123456

    ctrl_val = await amm.read_data(ADDR_CTRL)
    assert ctrl_val == CTRL_RESET_VAL, (
        f"CTRL reset readback 0x{ctrl_val:08X} != expected 0x{CTRL_RESET_VAL:08X}"
    )


@cocotb.test()
async def test_rw_csr_and_byte_enables(dut) -> None:
    """Verify RW CSR full-word and byte-enabled writes update outputs and readback."""
    amm, _ = await _setup(dut)

    # Full write
    full_val = 0xCAFEBC31
    waits = await amm.write(ADDR_CTRL, full_val, be=0xF)
    assert waits == 0
    got = await amm.read_data(ADDR_CTRL)
    assert got == (full_val & CTRL_MASK)
    assert int(dut.csr_ctrl_enable_out.value) == 1
    assert int(dut.csr_ctrl_mode_out.value) == 3
    assert int(dut.csr_ctrl_data_out.value) == 0xCAFEBC

    # Exercise selective byte enables
    cur = full_val & CTRL_MASK
    for be, new_val in [
        (0x1, 0x00000010),
        (0x2, 0x0000AA00),
        (0x4, 0x00BB0000),
        (0x8, 0x55000000),
        (0xA, 0x99887766),
        (0x5, 0x11223321),
        (0x0, 0xFFFFFFFF),
    ]:
        await amm.write(ADDR_CTRL, new_val, be=be)
        cur = apply_be(cur, new_val & CTRL_MASK, be) & CTRL_MASK
        got = await amm.read_data(ADDR_CTRL)
        assert got == cur, (
            f"CTRL byte-enable 0x{be:X} mismatch: got 0x{got:08X}, expected 0x{cur:08X}"
        )


@cocotb.test()
async def test_ro_roc_and_unmapped(dut) -> None:
    """Verify RO input sampling, ROC set/clear-on-read, and unmapped read_filler."""
    amm, _ = await _setup(dut)

    dut.csr_status_ready_in.value = 1
    dut.csr_status_err_set.value = 1
    await RisingEdge(dut.clk)
    dut.csr_status_err_set.value = 0
    await RisingEdge(dut.clk)

    # First read observes READY=1, ERR=1 and clears ERR
    st1 = await amm.read_data(ADDR_STATUS)
    assert st1 == 0x3, f"STATUS first read expected 0x3, got 0x{st1:X}"

    # Wait 1 cycle so legacy csr_status_ren_ff clears before next read
    await RisingEdge(dut.clk)
    st2 = await amm.read_data(ADDR_STATUS)
    assert st2 == 0x1, f"STATUS second read expected ERR cleared (0x1), got 0x{st2:X}"

    # Unmapped address returns read_filler
    unmapped = await amm.read_data(ADDR_UNMAPPED)
    assert unmapped == READ_FILLER, (
        f"Unmapped read expected 0x{READ_FILLER:08X}, got 0x{unmapped:08X}"
    )


@cocotb.test()
async def test_fifo_backpressure_and_variable_latency(dut) -> None:
    """Verify hardware='q' FIFO write waitrequest stalling and delayed read response."""
    amm, rst_mode = await _setup(dut)
    active_rst = reset_active_level(rst_mode)

    captured_writes: list[int] = []
    read_queue: deque[tuple[int, int]] = deque([(0x1234, 1), (0xABCD, 3)])

    async def _fifo_responder() -> None:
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

    responder = cocotb.start_soon(_fifo_responder())
    try:
        # Stall write with wready=0 for 3 cycles, then release
        dut.csr_fifo_data_wready.value = 0

        async def _release_wready() -> None:
            for _ in range(3):
                await RisingEdge(dut.clk)
            dut.csr_fifo_data_wready.value = 1

        cocotb.start_soon(_release_wready())
        waits = await amm.write(ADDR_FIFO, 0x0000BEEF)
        assert waits == 3, f"Expected 3 FIFO write wait cycles, got {waits}"
        await Timer(1, unit="ns")
        assert captured_writes == [0xBEEF]

        # Delayed FIFO reads
        val1, lat1 = await amm.read(ADDR_FIFO)
        assert val1 == 0x1234, f"FIFO read 1 expected 0x1234, got 0x{val1:X}"
        assert lat1 >= 2
        await RisingEdge(dut.clk)

        val2, lat2 = await amm.read(ADDR_FIFO)
        assert val2 == 0xABCD, f"FIFO read 2 expected 0xABCD, got 0x{val2:X}"
        assert lat2 > lat1
    finally:
        responder.cancel()
