"""Reusable Avalon-MM master BFM, Fabric Port B helper, and protocol monitor for cocotb + GHDL."""

from __future__ import annotations

from collections.abc import Callable, Sequence

import cocotb
from cocotb.triggers import FallingEdge, RisingEdge, Timer

MASK32 = 0xFFFFFFFF


def apply_be(old_val: int, new_val: int, be: int) -> int:
    """Apply 4-bit Avalon-MM byte enables to a 32-bit word."""
    result = old_val & MASK32
    new_val &= MASK32
    for byte_idx in range(4):
        if (be >> byte_idx) & 1:
            mask = 0xFF << (8 * byte_idx)
            result = (result & ~mask) | (new_val & mask)
    return result & MASK32


def reset_active_level(reset_mode: str) -> int:
    """Return active logic level (1 or 0) for Corsair register_reset mode."""
    if reset_mode in ("sync_pos", "async_pos"):
        return 1
    if reset_mode in ("sync_neg", "async_neg"):
        return 0
    raise ValueError(f"Unsupported reset_mode {reset_mode!r}")


def is_async_reset(reset_mode: str) -> bool:
    """Return True if reset_mode is asynchronous."""
    if reset_mode not in ("sync_pos", "sync_neg", "async_pos", "async_neg"):
        raise ValueError(f"Unsupported reset_mode {reset_mode!r}")
    return reset_mode.startswith("async_")


async def drive_reset(
    dut,
    reset_mode: str = "sync_pos",
    cycles: int = 3,
    *,
    idle_cb: Callable[[], None] | None = None,
) -> None:
    """Assert reset for ``cycles`` rising clock edges, then release cleanly."""
    active = reset_active_level(reset_mode)
    inactive = 1 - active

    if idle_cb is not None:
        idle_cb()
    dut.rst.value = active
    for _ in range(cycles):
        await RisingEdge(dut.clk)

    dut.rst.value = inactive
    await RisingEdge(dut.clk)


async def assert_no_spurious_rvalid(dut, cycles: int = 4) -> None:
    """Assert readdatavalid remains 0 across ``cycles`` consecutive rising edges."""
    for cycle in range(cycles):
        await RisingEdge(dut.clk)
        val = int(dut.readdatavalid.value)
        assert val == 0, f"Spurious readdatavalid=1 on idle cycle {cycle}"


class AvalonMMProtocolMonitor:
    """Background Avalon-MM protocol checker tracking outstanding reads and reset gating."""

    def __init__(
        self,
        dut,
        *,
        clk=None,
        reset_mode: str = "sync_pos",
        max_outstanding_reads: int = 1,
        check_rvalid_during_reset: bool = True,
    ) -> None:
        self.dut = dut
        self.clk = clk if clk is not None else dut.clk
        self.reset_mode = reset_mode
        self.active_rst = reset_active_level(reset_mode)
        self.max_outstanding_reads = max_outstanding_reads
        self.check_rvalid_during_reset = check_rvalid_during_reset

        self.outstanding_reads = 0
        self.errors: list[str] = []
        self._running = False
        self._task = None

    def start(self) -> None:
        """Start monitoring on every rising clock edge."""
        if self._task is not None:
            return
        self._running = True
        self._task = cocotb.start_soon(self._run())

    def stop(self) -> None:
        """Stop the background monitor task."""
        self._running = False
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def check(self) -> None:
        """Raise AssertionError if any protocol violation was recorded."""
        if self.errors:
            joined = "\n".join(self.errors)
            raise AssertionError(f"Avalon-MM protocol violations detected:\n{joined}")

    async def _run(self) -> None:
        cycle = 0
        while self._running:
            await RisingEdge(self.clk)
            cycle += 1

            rst_val = int(self.dut.rst.value)
            rvalid = int(self.dut.readdatavalid.value)
            read = int(self.dut.read.value)
            waitreq = int(self.dut.waitrequest.value)

            if rst_val == self.active_rst:
                if self.check_rvalid_during_reset and rvalid != 0:
                    self.errors.append(
                        f"Cycle {cycle}: readdatavalid={rvalid} while reset is active"
                    )
                self.outstanding_reads = 0
                continue

            if rvalid == 1:
                if self.outstanding_reads <= 0:
                    self.errors.append(
                        f"Cycle {cycle}: spurious readdatavalid=1 with no outstanding read"
                    )
                else:
                    self.outstanding_reads -= 1

            if read == 1 and waitreq == 0:
                self.outstanding_reads += 1
                if self.outstanding_reads > self.max_outstanding_reads:
                    self.errors.append(
                        f"Cycle {cycle}: outstanding_reads={self.outstanding_reads} "
                        f"exceeds limit {self.max_outstanding_reads}"
                    )


class AvalonMMMaster:
    """Avalon-MM master BFM with strict wait-state enforcement and response watchdogs."""

    def __init__(
        self,
        dut,
        *,
        clk=None,
        default_timeout: int = 20,
    ) -> None:
        self.dut = dut
        self.clk = clk if clk is not None else dut.clk
        self.default_timeout = default_timeout

    def idle(self) -> None:
        """Drive idle values on all Avalon-MM master outputs."""
        self.dut.address.value = 0
        self.dut.write.value = 0
        self.dut.writedata.value = 0
        self.dut.byteenable.value = 0xF
        self.dut.read.value = 0

    async def write(
        self,
        addr: int,
        data: int,
        be: int = 0xF,
        *,
        timeout: int | None = None,
    ) -> int:
        """Perform a single Avalon-MM write, holding signals across waitrequest=1.

        Returns the number of waitrequest stall cycles before acceptance.
        """
        limit = self.default_timeout if timeout is None else timeout
        data &= MASK32
        be &= 0xF

        self.dut.address.value = addr
        self.dut.writedata.value = data
        self.dut.byteenable.value = be
        self.dut.write.value = 1
        self.dut.read.value = 0

        wait_cycles = 0
        while True:
            await RisingEdge(self.clk)
            waitreq = int(self.dut.waitrequest.value)
            if waitreq == 0:
                self.dut.write.value = 0
                return wait_cycles
            wait_cycles += 1
            if wait_cycles >= limit:
                self.dut.write.value = 0
                raise TimeoutError(
                    f"Avalon-MM write timeout at addr=0x{addr:X}, data=0x{data:08X}, "
                    f"be=0x{be:X} after {wait_cycles} waitrequest cycles"
                )
            # Enforce Avalon-MM hold rule: keep address/writedata/byteenable/write stable.
            self.dut.address.value = addr
            self.dut.writedata.value = data
            self.dut.byteenable.value = be
            self.dut.write.value = 1

    async def write_burst(
        self,
        ops: Sequence[tuple[int, int, int]],
        *,
        timeout: int | None = None,
    ) -> list[int]:
        """Issue back-to-back Avalon-MM writes with zero idle cycles between commands.

        ``ops`` is a sequence of ``(addr, data, be)`` tuples.
        Returns a list of wait-state counts for each write.
        """
        if not ops:
            return []

        limit = self.default_timeout if timeout is None else timeout
        waits: list[int] = []
        self.dut.read.value = 0

        for addr, data, be in ops:
            data &= MASK32
            be &= 0xF
            self.dut.address.value = addr
            self.dut.writedata.value = data
            self.dut.byteenable.value = be
            self.dut.write.value = 1

            wait_cycles = 0
            while True:
                await RisingEdge(self.clk)
                if int(self.dut.waitrequest.value) == 0:
                    waits.append(wait_cycles)
                    break
                wait_cycles += 1
                if wait_cycles >= limit:
                    self.dut.write.value = 0
                    raise TimeoutError(
                        f"Avalon-MM write_burst timeout at addr=0x{addr:X} "
                        f"after {wait_cycles} waitrequest cycles"
                    )

        self.dut.write.value = 0
        return waits

    async def read(
        self,
        addr: int,
        *,
        timeout: int | None = None,
        change_addr_after_accept: int | Sequence[int] | None = None,
    ) -> tuple[int, int]:
        """Perform a single Avalon-MM read and return ``(readdata, latency_cycles)``.

        When ``change_addr_after_accept`` is provided, ``address`` is overwritten
        immediately on the cycle after read acceptance (and on each subsequent
        cycle if a sequence of addresses is given) to verify internal address
        latching.
        """
        limit = self.default_timeout if timeout is None else timeout

        self.dut.address.value = addr
        self.dut.read.value = 1
        self.dut.write.value = 0
        self.dut.byteenable.value = 0xF

        # Phase 1: wait for command acceptance (waitrequest == 0).
        wait_cycles = 0
        while True:
            await RisingEdge(self.clk)
            if int(self.dut.waitrequest.value) == 0:
                self.dut.read.value = 0
                break
            wait_cycles += 1
            if wait_cycles >= limit:
                self.dut.read.value = 0
                raise TimeoutError(
                    f"Avalon-MM read command timeout at addr=0x{addr:X} "
                    f"after {wait_cycles} waitrequest cycles"
                )
            self.dut.address.value = addr
            self.dut.read.value = 1

        # Optionally change address immediately after read acceptance.
        alt_addrs: list[int] = []
        if change_addr_after_accept is not None:
            if isinstance(change_addr_after_accept, int):
                alt_addrs = [change_addr_after_accept]
            else:
                alt_addrs = list(change_addr_after_accept)
            if alt_addrs:
                self.dut.address.value = alt_addrs[0]

        # Phase 2: wait for readdatavalid == 1 with bounded watchdog.
        for latency in range(1, limit + 1):
            await RisingEdge(self.clk)
            if int(self.dut.readdatavalid.value) == 1:
                return int(self.dut.readdata.value), latency
            if alt_addrs:
                self.dut.address.value = alt_addrs[min(latency, len(alt_addrs) - 1)]

        raise TimeoutError(
            f"Avalon-MM read response timeout at addr=0x{addr:X} after {limit} cycles"
        )

    async def read_data(
        self,
        addr: int,
        *,
        timeout: int | None = None,
        change_addr_after_accept: int | Sequence[int] | None = None,
    ) -> int:
        """Perform a single Avalon-MM read and return only ``readdata``."""
        data, _ = await self.read(
            addr,
            timeout=timeout,
            change_addr_after_accept=change_addr_after_accept,
        )
        return data

    async def read_then_write_back_to_back(
        self,
        read_addr: int,
        write_addr: int,
        write_data: int,
        write_be: int = 0xF,
        *,
        timeout: int | None = None,
    ) -> tuple[int, int, int]:
        """Issue a read immediately followed by a write on the very next cycle.

        Verifies Section 8.2 timing: the write is held across waitrequest=1 while
        the read completes, then accepted once waitrequest drops to 0.

        Returns ``(read_data, read_latency, write_wait_cycles)``.
        """
        limit = self.default_timeout if timeout is None else timeout
        write_data &= MASK32
        write_be &= 0xF

        # Cycle C0: issue read
        self.dut.address.value = read_addr
        self.dut.read.value = 1
        self.dut.write.value = 0
        self.dut.byteenable.value = 0xF

        cmd_waits = 0
        while True:
            await RisingEdge(self.clk)
            if int(self.dut.waitrequest.value) == 0:
                break
            cmd_waits += 1
            if cmd_waits >= limit:
                self.idle()
                raise TimeoutError(
                    f"read_then_write_back_to_back read accept timeout at 0x{read_addr:X}"
                )

        # Immediately drive write on the very next cycle (zero idle cycles)
        self.dut.read.value = 0
        self.dut.address.value = write_addr
        self.dut.writedata.value = write_data
        self.dut.byteenable.value = write_be
        self.dut.write.value = 1

        got_rdata: int | None = None
        read_latency = 0
        write_waits = 0
        write_done = False

        for cycle in range(1, limit + 1):
            await RisingEdge(self.clk)
            rvalid = int(self.dut.readdatavalid.value)
            waitreq = int(self.dut.waitrequest.value)

            if rvalid == 1:
                assert got_rdata is None, "Duplicate readdatavalid during read_then_write"
                got_rdata = int(self.dut.readdata.value)
                read_latency = cycle

            if not write_done:
                if waitreq == 0:
                    write_done = True
                    self.dut.write.value = 0
                else:
                    write_waits += 1

            if got_rdata is not None and write_done:
                return got_rdata, read_latency, write_waits

        self.idle()
        raise TimeoutError(
            f"read_then_write_back_to_back timeout (read_addr=0x{read_addr:X}, "
            f"write_addr=0x{write_addr:X}, got_rdata={got_rdata}, write_done={write_done})"
        )

    async def read_sequence_back_to_back(
        self,
        addrs: Sequence[int],
        *,
        timeout: int | None = None,
    ) -> list[tuple[int, int, int]]:
        """Issue back-to-back reads with zero idle cycles between commands (Section 8.3).

        As soon as ``addrs[i]`` is accepted (``waitrequest == 0``), ``addrs[i+1]``
        is driven immediately with ``read = 1`` and held across ``waitrequest = 1``
        until accepted.

        Returns a list of ``(readdata, latency_cycles, cmd_wait_cycles)`` tuples.
        """
        if not addrs:
            return []

        limit = self.default_timeout if timeout is None else timeout
        results: list[tuple[int, int, int]] = []
        self.dut.write.value = 0
        self.dut.byteenable.value = 0xF

        # Accept first read
        self.dut.address.value = addrs[0]
        self.dut.read.value = 1
        first_wait = 0
        while True:
            await RisingEdge(self.clk)
            if int(self.dut.waitrequest.value) == 0:
                break
            first_wait += 1
            if first_wait >= limit:
                self.idle()
                raise TimeoutError(
                    f"read_sequence_back_to_back accept timeout at 0x{addrs[0]:X}"
                )

        pending_wait = first_wait
        for idx in range(len(addrs)):
            has_next = idx + 1 < len(addrs)
            if has_next:
                self.dut.address.value = addrs[idx + 1]
                self.dut.read.value = 1
            else:
                self.dut.read.value = 0

            got_rdata: int | None = None
            read_latency = 0
            next_wait = 0
            next_accepted = not has_next

            for cycle in range(1, limit + 1):
                await RisingEdge(self.clk)
                rvalid = int(self.dut.readdatavalid.value)
                waitreq = int(self.dut.waitrequest.value)

                if rvalid == 1:
                    assert got_rdata is None, (
                        f"Duplicate readdatavalid on back-to-back read idx={idx}"
                    )
                    got_rdata = int(self.dut.readdata.value)
                    read_latency = cycle

                if not next_accepted:
                    if waitreq == 0:
                        next_accepted = True
                    else:
                        next_wait += 1

                if got_rdata is not None and next_accepted:
                    results.append((got_rdata, read_latency, pending_wait))
                    pending_wait = next_wait
                    break
            else:
                self.idle()
                raise TimeoutError(
                    f"read_sequence_back_to_back timeout at idx={idx} "
                    f"(addr=0x{addrs[idx]:X}, got_rdata={got_rdata}, "
                    f"next_accepted={next_accepted})"
                )

        self.dut.read.value = 0
        return results


class FabricRamPort:
    """Helper for driving and sampling a Corsair FPGA-side Port B RAM interface."""

    def __init__(self, dut, ram_name: str, *, clk=None) -> None:
        prefix = f"ram_{ram_name.lower()}"
        self.dut = dut
        self.clk = clk if clk is not None else dut.clk
        self.name = ram_name
        self.addr = getattr(dut, f"{prefix}_addr")
        self.wdata = getattr(dut, f"{prefix}_wdata")
        self.rdata = getattr(dut, f"{prefix}_rdata")
        self.we = getattr(dut, f"{prefix}_we")

    def idle(self) -> None:
        """Drive idle values on Port B inputs."""
        self.addr.value = 0
        self.wdata.value = 0
        self.we.value = 0

    def drive_write(self, word_idx: int, data: int) -> None:
        """Drive a Port B write for the upcoming rising edge (without advancing time)."""
        self.addr.value = word_idx
        self.wdata.value = data & MASK32
        self.we.value = 1

    def drive_read(self, word_idx: int) -> None:
        """Drive a Port B read address for the upcoming rising edge (without advancing time)."""
        self.addr.value = word_idx
        self.we.value = 0

    async def write(self, word_idx: int, data: int) -> None:
        """Perform a synchronous 1-cycle Port B write."""
        self.drive_write(word_idx, data)
        await RisingEdge(self.clk)
        self.we.value = 0

    async def read(self, word_idx: int) -> int:
        """Perform a synchronous 1-cycle Port B read and return the 32-bit word.

        Advances to 1 ns past the sampling rising edge so ``rdata`` has settled
        while keeping the simulation in ReadWrite phase for immediate follow-up
        signal assignments.
        """
        self.drive_read(word_idx)
        await RisingEdge(self.clk)
        await Timer(1, unit="ns")
        return int(self.rdata.value)

    async def read_pipelined(self, word_indices: Sequence[int]) -> list[int]:
        """Perform back-to-back zero-bubble pipelined Port B reads (1-cycle latency)."""
        if not word_indices:
            return []

        results: list[int] = []
        self.we.value = 0
        await FallingEdge(self.clk)
        self.addr.value = word_indices[0]
        for idx in range(len(word_indices)):
            await RisingEdge(self.clk)
            await FallingEdge(self.clk)
            results.append(int(self.rdata.value))
            if idx + 1 < len(word_indices):
                self.addr.value = word_indices[idx + 1]
        return results
