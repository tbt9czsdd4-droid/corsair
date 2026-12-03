"""Seeded randomized concurrent dual-port scoreboard & edge-case stress cocotb TB.

Exercises Corsair-generated mixed CSR+RAM Avalon-MM VHDL against real compiled
Quartus ``altera_mf`` (``altsyncram``) across two topologies:
- ``mixed_interleaved``: CTRL, FIFO (hardware='q'), SAMPLE_RAM (1024), STATUS (RO+ROC), CONFIG_RAM (256)
- ``adjacent_and_unaligned_base``: CTRL, ODD_RAM (300 @ 0x0004), TINY_RAM (1 @ 0x04B4), STATUS

Environment variables:
- ``CORSAIR_RAND_SEED``: integer PRNG seed (default ``42``)
- ``CORSAIR_RAND_CYCLES``: randomized scoreboard cycle count (default ``2200``)
- ``CORSAIR_RESET_MODE``: Corsair reset mode (default ``sync_pos``)
"""

from __future__ import annotations

import os
import random
from collections import deque
from dataclasses import dataclass, field

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, Timer

from amm_bfm import (
    MASK32,
    AvalonMMMaster,
    AvalonMMProtocolMonitor,
    FabricRamPort,
    apply_be,
    assert_no_spurious_rvalid,
    drive_reset,
    reset_active_level,
)

# ---------------------------------------------------------------------------
# Topology address constants (must match test_ghdl_ram.py / test_ghdl_ram_rand.py)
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
MIXED_CTRL_MASK = 0xFFFFFF31

ADJ_CTRL_ADDR = 0x0000
ADJ_ODD_BASE = 0x0004
ADJ_ODD_DEPTH = 300
ADJ_TINY_BASE = 0x04B4
ADJ_TINY_DEPTH = 1
ADJ_STATUS_ADDR = 0x04B8
ADJ_READ_FILLER = 0xDEADBEEF
ADJ_CTRL_RESET = 0x0
ADJ_CTRL_MASK = 0x1

MAX_STALL_WATCHDOG = 16
MAX_READ_WATCHDOG = 16


def _rand_seed() -> int:
    return int(os.environ.get("CORSAIR_RAND_SEED", "42"))


def _rand_cycles() -> int:
    return int(os.environ.get("CORSAIR_RAND_CYCLES", "2200"))


def _reset_mode() -> str:
    return os.environ.get("CORSAIR_RESET_MODE", "sync_pos")


@dataclass
class PortACmd:
    """Single Avalon-MM command driven on Port A."""

    kind: str  # "idle" | "write" | "read"
    addr: int = 0
    wdata: int = 0
    be: int = 0xF
    label: str = "IDLE"


@dataclass
class RamModel:
    """Golden model for one dual-port RAM instance."""

    name: str
    base_addr: int
    depth: int
    port_b: FabricRamPort
    mem: list[int] = field(init=False)
    boundary_indices: list[int] = field(init=False)

    def __post_init__(self) -> None:
        self.mem = [0] * self.depth
        if self.depth == 1:
            self.boundary_indices = [0]
        else:
            candidates = [0, 1, 2, self.depth // 2 - 1, self.depth // 2, self.depth - 2, self.depth - 1]
            self.boundary_indices = sorted({i for i in candidates if 0 <= i < self.depth})

    def contains_byte_addr(self, addr: int) -> bool:
        return (addr & 0x3) == 0 and self.base_addr <= addr <= self.base_addr + (self.depth - 1) * 4

    def word_index(self, addr: int) -> int:
        return (addr - self.base_addr) // 4

    def byte_addr(self, idx: int) -> int:
        return self.base_addr + 4 * idx

    def pick_index(self, rng: random.Random, *, exclude: int | None = None) -> int:
        if self.depth == 1:
            return 0
        for _ in range(16):
            if rng.random() < 0.35:
                idx = rng.choice(self.boundary_indices)
            else:
                idx = rng.randrange(self.depth)
            if idx != exclude:
                return idx
        # Deterministic fallback when depth >= 2
        return (0 if exclude != 0 else 1)


@dataclass
class ScoreboardStats:
    """Coverage counters verified at the end of every randomized scoreboard run."""

    cycles: int = 0
    pa_ram_writes: dict[str, int] = field(default_factory=dict)
    pa_ram_reads: dict[str, int] = field(default_factory=dict)
    pb_ram_writes: dict[str, int] = field(default_factory=dict)
    pb_ram_reads: dict[str, int] = field(default_factory=dict)
    be_seen: set[int] = field(default_factory=set)
    concurrent_rr_same: int = 0
    concurrent_ww_diff: int = 0
    concurrent_aw_br_diff: int = 0
    concurrent_ar_bw_diff: int = 0
    b2b_ww: int = 0
    b2b_rw: int = 0
    b2b_rr: int = 0
    b2b_wr: int = 0
    wait_stalls_seen: int = 0
    decoy_addr_changes: int = 0
    csr_writes: int = 0
    csr_reads: int = 0
    fifo_writes: int = 0
    fifo_reads: int = 0
    fifo_wready_stalls: int = 0
    status_roc_clears: int = 0
    unmapped_reads: int = 0
    unmapped_writes: int = 0
    misaligned_reads: int = 0
    misaligned_writes: int = 0
    midrun_resets: int = 0
    midread_resets: int = 0
    writes_blocked_by_reset: int = 0


class DualPortScoreboardEngine:
    """Cycle-accurate concurrent Port A (Avalon-MM) + Port B (Fabric) scoreboard."""

    def __init__(
        self,
        dut,
        *,
        topology: str,
        seed: int,
        reset_mode: str,
        rams: list[RamModel],
        read_filler: int,
        ctrl_addr: int,
        ctrl_reset: int,
        ctrl_mask: int,
        status_addr: int,
        unmapped_addrs: list[int],
        misaligned_addrs: list[int],
        fifo_addr: int | None = None,
    ) -> None:
        self.dut = dut
        self.topology = topology
        self.seed = seed
        self.rng = random.Random(seed)
        self.reset_mode = reset_mode
        self.active_rst = reset_active_level(reset_mode)
        self.inactive_rst = 1 - self.active_rst
        self.rams = rams
        self.ram_by_name = {r.name: r for r in rams}
        self.read_filler = read_filler
        self.ctrl_addr = ctrl_addr
        self.ctrl_reset = ctrl_reset
        self.ctrl_mask = ctrl_mask
        self.status_addr = status_addr
        self.fifo_addr = fifo_addr
        self.unmapped_addrs = unmapped_addrs
        self.misaligned_addrs = misaligned_addrs

        # Golden CSR state
        self.ctrl_val = ctrl_reset
        self.status_in_ff = 1  # READY (mixed) or OK (adjacent), both reset to 1
        self.status_err_ff = 0  # ERR (mixed only, roc + s), resets to 0
        self.fifo_captured_hw: list[int] = []
        self.fifo_expected_writes: list[int] = []

        # Golden controller / pipeline state
        self.rd_busy = False
        self.rd_is_ram = False
        self.expected_rvalid_now = False
        self.expected_rdata_now = 0
        self.pending_read_label = ""
        self.read_wait_cycles = 0

        # FIFO responder state (mixed_interleaved only)
        self.fifo_read_pending = False
        self.fifo_resp_countdown = 0
        self.fifo_resp_val = 0
        self.fifo_wready_zero_streak = 0

        # Port A Avalon-MM master state
        self.stalled_cmd: PortACmd | None = None
        self.stall_cycles = 0
        self.prev_accepted_kind: str = "idle"
        self.prev_cycle_accepted = False
        self.force_b2b_remaining = 0

        # Port B expected read data after previous rising edge (None => DONT_CARE)
        self.port_b_expected: dict[str, int | None] = {r.name: None for r in rams}

        # Diagnostics & coverage
        self.cycle = 0
        self.history: deque[str] = deque(maxlen=30)
        self.stats = ScoreboardStats(
            pa_ram_writes={r.name: 0 for r in rams},
            pa_ram_reads={r.name: 0 for r in rams},
            pb_ram_writes={r.name: 0 for r in rams},
            pb_ram_reads={r.name: 0 for r in rams},
        )

    def _fail(self, msg: str) -> None:
        recent = "\n  ".join(self.history)
        raise AssertionError(
            f"Scoreboard failure [topology={self.topology}, seed={self.seed}, "
            f"cycle={self.cycle}]: {msg}\n"
            f"Stats: pa_w={self.stats.pa_ram_writes}, pa_r={self.stats.pa_ram_reads}, "
            f"pb_w={self.stats.pb_ram_writes}, pb_r={self.stats.pb_ram_reads}, "
            f"stalls={self.stats.wait_stalls_seen}, resets={self.stats.midrun_resets}\n"
            f"Recent cycles:\n  {recent}"
        )

    def _lookup_ram(self, addr: int) -> tuple[RamModel, int] | None:
        for ram in self.rams:
            if ram.contains_byte_addr(addr):
                return ram, ram.word_index(addr)
        return None

    def _apply_reset_to_model(self) -> None:
        """Apply runtime reset semantics: reset CSRs & bus FSM, preserve all RAMs."""
        self.ctrl_val = self.ctrl_reset
        self.status_in_ff = 1
        self.status_err_ff = 0
        self.rd_busy = False
        self.rd_is_ram = False
        self.expected_rvalid_now = False
        self.expected_rdata_now = 0
        self.pending_read_label = ""
        self.read_wait_cycles = 0
        self.fifo_read_pending = False
        self.fifo_resp_countdown = 0
        self.fifo_resp_val = 0
        self.stalled_cmd = None
        self.stall_cycles = 0
        self.prev_accepted_kind = "idle"
        self.prev_cycle_accepted = False

    def _check_settled_outputs(self, *, in_reset: bool) -> None:
        """Verify all registered outputs at FallingEdge (5 ns after previous rising edge)."""
        got_rvalid = int(self.dut.readdatavalid.value)
        if in_reset:
            if got_rvalid != 0:
                self._fail(f"readdatavalid={got_rvalid} during active reset")
        else:
            exp_rv = 1 if self.expected_rvalid_now else 0
            if got_rvalid != exp_rv:
                self._fail(
                    f"readdatavalid mismatch: got={got_rvalid}, expected={exp_rv} "
                    f"(pending_read={self.pending_read_label!r})"
                )
            if self.expected_rvalid_now:
                got_rdata = int(self.dut.readdata.value)
                if got_rdata != self.expected_rdata_now:
                    self._fail(
                        f"Port A readdata mismatch ({self.pending_read_label}): "
                        f"got=0x{got_rdata:08X}, expected=0x{self.expected_rdata_now:08X}"
                    )

        # Verify live CSR output ports match golden CTRL register
        if self.topology == "mixed_interleaved":
            got_en = int(self.dut.csr_ctrl_enable_out.value)
            got_mode = int(self.dut.csr_ctrl_mode_out.value)
            got_data = int(self.dut.csr_ctrl_data_out.value)
            exp_en = self.ctrl_val & 0x1
            exp_mode = (self.ctrl_val >> 4) & 0x3
            exp_data = (self.ctrl_val >> 8) & 0xFFFFFF
            if (got_en, got_mode, got_data) != (exp_en, exp_mode, exp_data):
                self._fail(
                    f"CTRL output mismatch: got=(en={got_en}, mode={got_mode}, data=0x{got_data:06X}), "
                    f"expected=(en={exp_en}, mode={exp_mode}, data=0x{exp_data:06X})"
                )
        else:
            got_en = int(self.dut.csr_ctrl_en_out.value)
            exp_en = self.ctrl_val & 0x1
            if got_en != exp_en:
                self._fail(f"CTRL.EN output mismatch: got={got_en}, expected={exp_en}")

        # Verify Port B read outputs for every RAM (Port B runs even during reset)
        for ram in self.rams:
            exp_b = self.port_b_expected[ram.name]
            if exp_b is not None:
                got_b = int(ram.port_b.rdata.value)
                if got_b != exp_b:
                    self._fail(
                        f"Port B rdata mismatch on {ram.name}: "
                        f"got=0x{got_b:08X}, expected=0x{exp_b:08X}"
                    )

    def _choose_port_a_cmd(self, *, force_active: bool = False) -> PortACmd:
        """Generate a random Port A Avalon-MM command (or idle with decoy address)."""
        rng = self.rng
        if not force_active and rng.random() < 0.14:
            # Idle cycle; drive a random decoy address/writedata/byteenable to test
            # internal rd_addr_ff latching whenever a read is in flight.
            decoy_addr = rng.choice(
                [self.ctrl_addr, self.status_addr, self.rams[0].base_addr, self.rams[-1].base_addr]
                + self.unmapped_addrs
            )
            if self.rd_busy:
                self.stats.decoy_addr_changes += 1
            return PortACmd(
                kind="idle",
                addr=decoy_addr,
                wdata=rng.getrandbits(32),
                be=rng.randrange(16),
                label=f"IDLE(decoy=0x{decoy_addr:04X})",
            )

        roll = rng.random()
        is_write = rng.random() < 0.5

        if roll < 0.62:
            # Target one of the RAMs
            ram = rng.choice(self.rams)
            idx = ram.pick_index(rng)
            addr = ram.byte_addr(idx)
            if is_write:
                be = rng.randrange(16)
                wdata = rng.getrandbits(32)
                return PortACmd("write", addr, wdata, be, f"W:{ram.name}[{idx}] be={be:X}")
            return PortACmd("read", addr, rng.getrandbits(32), 0xF, f"R:{ram.name}[{idx}]")

        if roll < 0.84:
            # Target a CSR
            csr_choices = [self.ctrl_addr, self.status_addr]
            if self.fifo_addr is not None:
                csr_choices.append(self.fifo_addr)
            addr = rng.choice(csr_choices)
            if is_write:
                be = rng.randrange(16)
                wdata = rng.getrandbits(32)
                name = (
                    "CTRL"
                    if addr == self.ctrl_addr
                    else ("FIFO" if addr == self.fifo_addr else "STATUS")
                )
                return PortACmd("write", addr, wdata, be, f"W:{name} be={be:X}")
            name = (
                "CTRL"
                if addr == self.ctrl_addr
                else ("FIFO" if addr == self.fifo_addr else "STATUS")
            )
            return PortACmd("read", addr, rng.getrandbits(32), 0xF, f"R:{name}")

        if roll < 0.93:
            # Unmapped word-aligned address
            addr = rng.choice(self.unmapped_addrs)
            if is_write:
                return PortACmd("write", addr, rng.getrandbits(32), rng.randrange(16), f"W:UNMAP(0x{addr:04X})")
            return PortACmd("read", addr, rng.getrandbits(32), 0xF, f"R:UNMAP(0x{addr:04X})")

        # Misaligned byte offset inside RAM or CSR range
        addr = rng.choice(self.misaligned_addrs)
        if is_write:
            return PortACmd("write", addr, rng.getrandbits(32), rng.randrange(16), f"W:MISALIGN(0x{addr:04X})")
        return PortACmd("read", addr, rng.getrandbits(32), 0xF, f"R:MISALIGN(0x{addr:04X})")

    def _drive_port_a(self, cmd: PortACmd) -> None:
        self.dut.address.value = cmd.addr
        self.dut.writedata.value = cmd.wdata & MASK32
        self.dut.byteenable.value = cmd.be & 0xF
        self.dut.write.value = 1 if cmd.kind == "write" else 0
        self.dut.read.value = 1 if cmd.kind == "read" else 0

    def _predict_port_a_ram_action(
        self, cmd: PortACmd, *, rst_active: bool
    ) -> tuple[str | None, str | None, int | None]:
        """Predict whether Port A will actually read or write a RAM on this rising edge.

        Returns ``(ram_name, 'write'|'read'|None, word_idx)``.
        Note: RAM writes and reads are NEVER gated by FIFO wready, only by
        ``rst_active`` and ``rd_busy``.
        """
        if rst_active or self.rd_busy or cmd.kind == "idle":
            return None, None, None
        hit = self._lookup_ram(cmd.addr)
        if hit is None:
            return None, None, None
        ram, idx = hit
        return ram.name, cmd.kind, idx

    async def run(self, total_cycles: int, *, reset_schedule: list[int] | None = None) -> ScoreboardStats:
        """Run ``total_cycles`` clock edges of concurrent randomized dual-port traffic."""
        if reset_schedule is None:
            # Schedule 3 mid-run resets spaced across the run to exercise idle,
            # mid-read, and write-during-reset recovery while preserving RAMs.
            reset_schedule = [
                total_cycles // 4,
                total_cycles // 2,
                (3 * total_cycles) // 4,
            ]
        reset_set = set(reset_schedule)
        reset_countdown = 0

        # Align to FallingEdge before cycle 0
        await FallingEdge(self.dut.clk)

        in_reset_prev = False
        for c in range(total_cycles):
            self.cycle = c
            self.stats.cycles += 1

            # ------------------------------------------------------------------
            # 1. Check all settled outputs from rising edge (c - 1)
            # ------------------------------------------------------------------
            if c > 0:
                self._check_settled_outputs(in_reset=in_reset_prev)

            # ------------------------------------------------------------------
            # 2. Decide whether runtime reset is active on rising edge c
            # ------------------------------------------------------------------
            if reset_countdown > 0:
                rst_this_cycle = True
                reset_countdown -= 1
            elif c in reset_set:
                # Start a 2-cycle reset pulse. Track whether we interrupted a read.
                rst_this_cycle = True
                reset_countdown = 1
                self.stats.midrun_resets += 1
                if self.rd_busy:
                    self.stats.midread_resets += 1
            else:
                rst_this_cycle = False

            self.dut.rst.value = self.active_rst if rst_this_cycle else self.inactive_rst

            # ------------------------------------------------------------------
            # 3. Drive CSR & FIFO sideband inputs for rising edge c
            # ------------------------------------------------------------------
            fifo_wready = 1
            fifo_rvalid_drv = 0
            fifo_rdata_drv = 0
            status_in_drv = 1
            status_err_set_drv = 0

            if self.topology == "mixed_interleaved":
                status_in_drv = self.rng.randint(0, 1)
                status_err_set_drv = 1 if self.rng.random() < 0.08 else 0
                self.dut.csr_status_ready_in.value = status_in_drv
                self.dut.csr_status_err_set.value = status_err_set_drv

                # Randomize FIFO wready backpressure with bounded streak <= 3
                if not rst_this_cycle and self.fifo_wready_zero_streak < 3 and self.rng.random() < 0.25:
                    fifo_wready = 0
                    self.fifo_wready_zero_streak += 1
                else:
                    fifo_wready = 1
                    self.fifo_wready_zero_streak = 0
                self.dut.csr_fifo_data_wready.value = fifo_wready

                # FIFO read responder: count down and drive rvalid for 1 edge
                if rst_this_cycle:
                    fifo_rvalid_drv = 0
                    fifo_rdata_drv = 0
                elif self.fifo_read_pending:
                    if self.fifo_resp_countdown > 1:
                        self.fifo_resp_countdown -= 1
                        fifo_rvalid_drv = 0
                    elif self.fifo_resp_countdown == 1:
                        self.fifo_resp_countdown = 0
                        fifo_rvalid_drv = 1
                        fifo_rdata_drv = self.fifo_resp_val
                    else:
                        # Already drove rvalid on previous cycle; now drop to 0
                        fifo_rvalid_drv = 0
                        self.fifo_read_pending = False
                self.dut.csr_fifo_data_rvalid.value = fifo_rvalid_drv
                self.dut.csr_fifo_data_in.value = fifo_rdata_drv
            else:
                status_in_drv = self.rng.randint(0, 1)
                self.dut.csr_status_ok_in.value = status_in_drv

            # ------------------------------------------------------------------
            # 4. Choose & drive Port A Avalon-MM command (obeying waitrequest hold)
            # ------------------------------------------------------------------
            if rst_this_cycle:
                # During reset, intentionally issue RAM/CSR writes to verify
                # write blocking during reset.
                self.stalled_cmd = None
                self.stall_cycles = 0
                ram_target = self.rng.choice(self.rams)
                idx_target = ram_target.pick_index(self.rng)
                pa_cmd = PortACmd(
                    "write",
                    ram_target.byte_addr(idx_target),
                    self.rng.getrandbits(32),
                    0xF,
                    f"RST_W:{ram_target.name}[{idx_target}]",
                )
                self.stats.writes_blocked_by_reset += 1
            elif self.stalled_cmd is not None:
                # Avalon-MM strict hold rule across waitrequest=1
                pa_cmd = self.stalled_cmd
            else:
                # Periodically burst back-to-back zero-bubble commands
                if self.force_b2b_remaining > 0:
                    self.force_b2b_remaining -= 1
                    pa_cmd = self._choose_port_a_cmd(force_active=True)
                else:
                    if self.rng.random() < 0.15:
                        self.force_b2b_remaining = self.rng.randint(3, 8)
                    pa_cmd = self._choose_port_a_cmd(force_active=(self.force_b2b_remaining > 0))

            self._drive_port_a(pa_cmd)

            # Predict exact Port A RAM hit for collision avoidance with Port B
            pa_ram_name, pa_ram_op, pa_ram_idx = self._predict_port_a_ram_action(
                pa_cmd, rst_active=rst_this_cycle
            )

            # ------------------------------------------------------------------
            # 5. Choose & drive Port B for EVERY RAM (concurrent with Port A!)
            # ------------------------------------------------------------------
            pb_ops: dict[str, tuple[str, int, int]] = {}  # name -> (op, idx, wdata)
            for ram in self.rams:
                pa_hits_this = pa_ram_name == ram.name
                if pa_hits_this and pa_ram_op == "write":
                    # Port A is writing (ram, pa_ram_idx) on this rising edge:
                    # - Forbidden: Port B write to pa_ram_idx
                    # - Forbidden to check: Port B read of pa_ram_idx (DONT_CARE)
                    if ram.depth == 1:
                        # Single-word RAM: Port B must not write; read output is DONT_CARE.
                        ram.port_b.drive_read(0)
                        pb_ops[ram.name] = ("read_dc", 0, 0)
                    else:
                        idx_b = ram.pick_index(self.rng, exclude=pa_ram_idx)
                        if self.rng.random() < 0.5:
                            wdata_b = self.rng.getrandbits(32)
                            ram.port_b.drive_write(idx_b, wdata_b)
                            pb_ops[ram.name] = ("write", idx_b, wdata_b)
                            self.stats.concurrent_ww_diff += 1
                        else:
                            ram.port_b.drive_read(idx_b)
                            pb_ops[ram.name] = ("read", idx_b, 0)
                            self.stats.concurrent_aw_br_diff += 1
                elif pa_hits_this and pa_ram_op == "read":
                    # Port A is reading (ram, pa_ram_idx) on this rising edge:
                    # - Allowed & encouraged: Port B simultaneous read of SAME address!
                    # - Allowed (if depth >= 2): Port B write to DIFFERENT address!
                    # - Forbidden: Port B write to pa_ram_idx (would make Port A read DONT_CARE)
                    if ram.depth == 1:
                        ram.port_b.drive_read(0)
                        pb_ops[ram.name] = ("read", 0, 0)
                        self.stats.concurrent_rr_same += 1
                    elif self.rng.random() < 0.45:
                        # Simultaneous same-address read on both ports!
                        ram.port_b.drive_read(pa_ram_idx)  # type: ignore[arg-type]
                        pb_ops[ram.name] = ("read", pa_ram_idx, 0)  # type: ignore[arg-type]
                        self.stats.concurrent_rr_same += 1
                    elif self.rng.random() < 0.65:
                        idx_b = ram.pick_index(self.rng, exclude=pa_ram_idx)
                        wdata_b = self.rng.getrandbits(32)
                        ram.port_b.drive_write(idx_b, wdata_b)
                        pb_ops[ram.name] = ("write", idx_b, wdata_b)
                        self.stats.concurrent_ar_bw_diff += 1
                    else:
                        idx_b = ram.pick_index(self.rng)
                        ram.port_b.drive_read(idx_b)
                        pb_ops[ram.name] = ("read", idx_b, 0)
                        if idx_b == pa_ram_idx:
                            self.stats.concurrent_rr_same += 1
                else:
                    # Port A does not touch this RAM on this rising edge:
                    # Port B has complete freedom (including during runtime rst!).
                    idx_b = ram.pick_index(self.rng)
                    if self.rng.random() < 0.48:
                        wdata_b = self.rng.getrandbits(32)
                        ram.port_b.drive_write(idx_b, wdata_b)
                        pb_ops[ram.name] = ("write", idx_b, wdata_b)
                    else:
                        ram.port_b.drive_read(idx_b)
                        pb_ops[ram.name] = ("read", idx_b, 0)

            # ------------------------------------------------------------------
            # 6. Wait 2 ns for combinational outputs (waitrequest, FIFO wen/ren)
            #    to settle, verify waitrequest, and step the golden model.
            # ------------------------------------------------------------------
            await Timer(2, unit="ns")

            got_waitreq = int(self.dut.waitrequest.value)
            # Predict exact combinational waitrequest from Section 7.5:
            # waitrequest = 1 when (rd_busy or rst_active or (write and not any_ram_hit and wready=0))
            is_fifo_write_req = (
                self.fifo_addr is not None
                and pa_cmd.kind == "write"
                and pa_cmd.addr == self.fifo_addr
            )
            exp_waitreq = 1 if (
                self.rd_busy
                or rst_this_cycle
                or (is_fifo_write_req and fifo_wready == 0)
            ) else 0
            if got_waitreq != exp_waitreq:
                self._fail(
                    f"waitrequest mismatch: got={got_waitreq}, expected={exp_waitreq} "
                    f"(cmd={pa_cmd.label}, rd_busy={self.rd_busy}, rst={rst_this_cycle}, "
                    f"fifo_wready={fifo_wready})"
                )

            # Log concise cycle record for failure diagnostics
            pb_summary = ",".join(
                f"{n}:{op[0]}@{idx}" for n, (op, idx, _) in pb_ops.items()
            )
            self.history.append(
                f"[c={c:04d}] rst={int(rst_this_cycle)} PA={pa_cmd.label} wreq={got_waitreq} "
                f"rd_busy={int(self.rd_busy)} PB=({pb_summary})"
            )

            # Capture FIFO hardware write strobe before rising edge
            if self.topology == "mixed_interleaved" and not rst_this_cycle:
                if (
                    int(self.dut.csr_fifo_data_wen.value) == 1
                    and int(self.dut.csr_fifo_data_wready.value) == 1
                ):
                    self.fifo_captured_hw.append(int(self.dut.csr_fifo_data_out.value))

            # Advance Port B golden memory & expected outputs (independent of rst!)
            next_pb_expected: dict[str, int | None] = {}
            for ram in self.rams:
                op, idx_b, wdata_b = pb_ops[ram.name]
                if op == "write":
                    ram.mem[idx_b] = wdata_b & MASK32
                    # NEW_DATA_NO_NBE_READ on Port B returns newly written word
                    next_pb_expected[ram.name] = wdata_b & MASK32
                    self.stats.pb_ram_writes[ram.name] += 1
                elif op == "read":
                    next_pb_expected[ram.name] = ram.mem[idx_b]
                    self.stats.pb_ram_reads[ram.name] += 1
                else:
                    # read_dc: depth=1 simultaneous Port A write -> DONT_CARE on q_b
                    next_pb_expected[ram.name] = None
            self.port_b_expected = next_pb_expected

            # Advance Port A / CSR / controller golden state for rising edge c
            if rst_this_cycle:
                self._apply_reset_to_model()
                in_reset_prev = True
            else:
                in_reset_prev = False

                # Check command acceptance / stall on Port A
                accepted_now = False
                if pa_cmd.kind != "idle":
                    if got_waitreq == 1:
                        self.stalled_cmd = pa_cmd
                        self.stall_cycles += 1
                        self.stats.wait_stalls_seen += 1
                        if is_fifo_write_req and fifo_wready == 0 and not self.rd_busy:
                            self.stats.fifo_wready_stalls += 1
                        if self.stall_cycles > MAX_STALL_WATCHDOG:
                            self._fail(
                                f"Port A command stall watchdog exceeded ({self.stall_cycles} cycles) "
                                f"on {pa_cmd.label}"
                            )
                    else:
                        accepted_now = True
                        self.stalled_cmd = None
                        self.stall_cycles = 0

                # Track back-to-back transition coverage
                if accepted_now and self.prev_cycle_accepted:
                    pair = (self.prev_accepted_kind, pa_cmd.kind)
                    if pair == ("write", "write"):
                        self.stats.b2b_ww += 1
                    elif pair == ("read", "write"):
                        self.stats.b2b_rw += 1
                    elif pair == ("read", "read"):
                        self.stats.b2b_rr += 1
                    elif pair == ("write", "read"):
                        self.stats.b2b_wr += 1

                # Snapshot pre-edge CSR state for reads accepted on this rising edge
                pre_ctrl = self.ctrl_val
                pre_status_in = self.status_in_ff
                pre_status_err = self.status_err_ff

                # Compute next-cycle controller & response state
                next_rd_busy = self.rd_busy
                next_rd_is_ram = self.rd_is_ram
                next_exp_rvalid = False
                next_exp_rdata = 0
                next_pending_label = self.pending_read_label

                if self.rd_busy:
                    # A read was already in flight before rising edge c
                    if self.rd_is_ram:
                        # RAM read returned valid on previous edge; clears now
                        next_rd_busy = False
                        next_rd_is_ram = False
                        next_exp_rvalid = False
                        self.read_wait_cycles = 0
                    else:
                        if self.expected_rvalid_now:
                            # CSR / FIFO read had rvalid=1 before edge c; clears now
                            next_rd_busy = False
                            next_exp_rvalid = False
                            self.read_wait_cycles = 0
                        else:
                            # Still waiting for FIFO csr_fifo_data_rvalid
                            self.read_wait_cycles += 1
                            if self.read_wait_cycles > MAX_READ_WATCHDOG:
                                self._fail(
                                    f"Read response watchdog exceeded ({self.read_wait_cycles} cycles) "
                                    f"for {self.pending_read_label}"
                                )
                            if fifo_rvalid_drv == 1:
                                next_exp_rvalid = True
                                next_exp_rdata = fifo_rdata_drv & 0xFFFF
                elif accepted_now and pa_cmd.kind == "read":
                    # New read accepted on rising edge c
                    next_rd_busy = True
                    next_pending_label = pa_cmd.label
                    self.read_wait_cycles = 0
                    hit = self._lookup_ram(pa_cmd.addr)
                    if hit is not None:
                        ram, idx = hit
                        next_rd_is_ram = True
                        next_exp_rvalid = True
                        next_exp_rdata = ram.mem[idx]
                        self.stats.pa_ram_reads[ram.name] += 1
                    elif pa_cmd.addr == self.ctrl_addr:
                        next_rd_is_ram = False
                        next_exp_rvalid = True
                        next_exp_rdata = pre_ctrl
                        self.stats.csr_reads += 1
                    elif pa_cmd.addr == self.status_addr:
                        next_rd_is_ram = False
                        next_exp_rvalid = True
                        if self.topology == "mixed_interleaved":
                            next_exp_rdata = (pre_status_err << 1) | pre_status_in
                        else:
                            next_exp_rdata = pre_status_in
                        self.stats.csr_reads += 1
                    elif self.fifo_addr is not None and pa_cmd.addr == self.fifo_addr:
                        next_rd_is_ram = False
                        next_exp_rvalid = False
                        # Verify DUT asserts csr_fifo_data_ren on acceptance edge
                        if int(self.dut.csr_fifo_data_ren.value) != 1:
                            self._fail("csr_fifo_data_ren != 1 on FIFO read accept edge")
                        self.fifo_read_pending = True
                        self.fifo_resp_countdown = self.rng.randint(1, 4)
                        self.fifo_resp_val = self.rng.getrandbits(16)
                        self.stats.fifo_reads += 1
                    else:
                        next_rd_is_ram = False
                        next_exp_rvalid = True
                        next_exp_rdata = self.read_filler
                        if (pa_cmd.addr & 0x3) != 0:
                            self.stats.misaligned_reads += 1
                        else:
                            self.stats.unmapped_reads += 1
                elif accepted_now and pa_cmd.kind == "write":
                    # New write accepted on rising edge c
                    hit = self._lookup_ram(pa_cmd.addr)
                    if hit is not None:
                        ram, idx = hit
                        ram.mem[idx] = apply_be(ram.mem[idx], pa_cmd.wdata, pa_cmd.be)
                        self.stats.pa_ram_writes[ram.name] += 1
                        self.stats.be_seen.add(pa_cmd.be & 0xF)
                    elif pa_cmd.addr == self.ctrl_addr:
                        self.ctrl_val = (
                            apply_be(self.ctrl_val, pa_cmd.wdata, pa_cmd.be) & self.ctrl_mask
                        )
                        self.stats.csr_writes += 1
                    elif self.fifo_addr is not None and pa_cmd.addr == self.fifo_addr:
                        self.fifo_expected_writes.append(pa_cmd.wdata & 0xFFFF)
                        self.stats.fifo_writes += 1
                    elif pa_cmd.addr == self.status_addr:
                        # STATUS is RO/ROC: writes are ignored
                        self.stats.csr_writes += 1
                    else:
                        if (pa_cmd.addr & 0x3) != 0:
                            self.stats.misaligned_writes += 1
                        else:
                            self.stats.unmapped_writes += 1

                # Update STATUS flip-flops (matches regmap_vhdl.j2 priority)
                self.status_in_ff = status_in_drv
                if self.topology == "mixed_interleaved":
                    if status_err_set_drv == 1:
                        self.status_err_ff = 1
                    elif (
                        not self.rd_busy
                        and accepted_now
                        and pa_cmd.kind == "read"
                        and pa_cmd.addr == self.status_addr
                    ):
                        if pre_status_err == 1:
                            self.stats.status_roc_clears += 1
                        self.status_err_ff = 0

                self.rd_busy = next_rd_busy
                self.rd_is_ram = next_rd_is_ram
                self.expected_rvalid_now = next_exp_rvalid
                self.expected_rdata_now = next_exp_rdata
                self.pending_read_label = next_pending_label

                if accepted_now:
                    self.prev_accepted_kind = pa_cmd.kind
                    self.prev_cycle_accepted = True
                elif pa_cmd.kind == "idle":
                    # Only clear back-to-back tracker when master actually goes idle
                    # (a stalled command held across waitrequest=1 IS still back-to-back!)
                    self.prev_cycle_accepted = False

            # ------------------------------------------------------------------
            # 7. Advance to rising edge c (DUT latches all driven inputs)
            # ------------------------------------------------------------------
            await RisingEdge(self.dut.clk)
            await FallingEdge(self.dut.clk)

        # Final check of outputs produced on the very last rising edge
        self._check_settled_outputs(in_reset=in_reset_prev)

        # Drain any pending read cleanly so the bus returns to idle before sweep
        self.dut.rst.value = self.inactive_rst
        self.dut.read.value = 0
        self.dut.write.value = 0
        for ram in self.rams:
            ram.port_b.we.value = 0

        if self.topology == "mixed_interleaved":
            self.dut.csr_fifo_data_wready.value = 1
        drain_steps = 0
        while self.rd_busy:
            drain_steps += 1
            if drain_steps > MAX_READ_WATCHDOG:
                self._fail("Timeout draining final pending read at end of randomized run")
            if self.topology == "mixed_interleaved":
                if self.fifo_read_pending and self.fifo_resp_countdown >= 1:
                    self.fifo_resp_countdown -= 1
                    if self.fifo_resp_countdown == 0:
                        self.dut.csr_fifo_data_in.value = self.fifo_resp_val
                        self.dut.csr_fifo_data_rvalid.value = 1
                    else:
                        self.dut.csr_fifo_data_rvalid.value = 0
                else:
                    self.dut.csr_fifo_data_rvalid.value = 0
            await RisingEdge(self.dut.clk)
            await FallingEdge(self.dut.clk)
            if int(self.dut.readdatavalid.value) == 1 and self.fifo_read_pending:
                got = int(self.dut.readdata.value)
                if got != self.fifo_resp_val:
                    self._fail(
                        f"Final drained FIFO read mismatch: got=0x{got:08X}, "
                        f"expected=0x{self.fifo_resp_val:08X}"
                    )
                self.fifo_read_pending = False
            if int(self.dut.waitrequest.value) == 0:
                self.rd_busy = False

        if self.topology == "mixed_interleaved":
            self.dut.csr_fifo_data_rvalid.value = 0
            if self.fifo_captured_hw != self.fifo_expected_writes:
                self._fail(
                    f"FIFO captured writes mismatch: hw_len={len(self.fifo_captured_hw)} "
                    f"exp_len={len(self.fifo_expected_writes)}"
                )

        return self.stats

    async def verify_full_memory_coherence(self, amm: AvalonMMMaster) -> None:
        """Sweep EVERY word of every RAM via Port B and boundary/sampled words via Port A."""
        # Ensure clean idle state
        amm.idle()
        await assert_no_spurious_rvalid(self.dut, cycles=2)

        for ram in self.rams:
            # 1. Full-array pipelined Port B read sweep (catches ANY silent corruption)
            all_indices = list(range(ram.depth))
            got_all = await ram.port_b.read_pipelined(all_indices)
            for idx, (got, exp) in enumerate(zip(got_all, ram.mem)):
                if got != exp:
                    self._fail(
                        f"End-of-run Port B full-sweep mismatch on {ram.name}[{idx}]: "
                        f"got=0x{got:08X}, expected=0x{exp:08X}"
                    )

            # 2. Port A boundary + sampled word coherence check
            sample_set = set(ram.boundary_indices)
            step = max(1, ram.depth // 32)
            sample_set.update(range(0, ram.depth, step))
            for idx in sorted(sample_set):
                got, lat = await amm.read(
                    ram.byte_addr(idx),
                    change_addr_after_accept=self.unmapped_addrs[0],
                )
                if lat != 1:
                    self._fail(f"End-of-run Port A read latency={lat} != 1 on {ram.name}[{idx}]")
                if got != ram.mem[idx]:
                    self._fail(
                        f"End-of-run Port A sweep mismatch on {ram.name}[{idx}]: "
                        f"got=0x{got:08X}, expected=0x{ram.mem[idx]:08X}"
                    )

        # 3. Verify CTRL CSR still matches golden value
        got_ctrl, lat = await amm.read(self.ctrl_addr)
        if lat != 1 or got_ctrl != self.ctrl_val:
            self._fail(
                f"End-of-run CTRL mismatch: got=0x{got_ctrl:08X} (lat={lat}), "
                f"expected=0x{self.ctrl_val:08X}"
            )


def _assert_coverage(stats: ScoreboardStats, topology: str, rams: list[RamModel]) -> None:
    """Ensure the randomized run meaningfully exercised every required feature."""
    assert stats.cycles >= 2000, f"Expected >= 2000 cycles, ran {stats.cycles}"
    assert stats.be_seen == set(range(16)), (
        f"Not all 16 byteenable values exercised: missing {set(range(16)) - stats.be_seen}"
    )
    for ram in rams:
        assert stats.pa_ram_writes[ram.name] >= 80, (
            f"Too few Port A writes to {ram.name}: {stats.pa_ram_writes[ram.name]}"
        )
        assert stats.pa_ram_reads[ram.name] >= 80, (
            f"Too few Port A reads from {ram.name}: {stats.pa_ram_reads[ram.name]}"
        )
        assert stats.pb_ram_writes[ram.name] >= 150, (
            f"Too few Port B writes to {ram.name}: {stats.pb_ram_writes[ram.name]}"
        )
        assert stats.pb_ram_reads[ram.name] >= 150, (
            f"Too few Port B reads from {ram.name}: {stats.pb_ram_reads[ram.name]}"
        )

    assert stats.concurrent_rr_same >= 20, f"concurrent_rr_same={stats.concurrent_rr_same}"
    assert stats.concurrent_ww_diff >= 30, f"concurrent_ww_diff={stats.concurrent_ww_diff}"
    assert stats.concurrent_aw_br_diff >= 30, f"concurrent_aw_br_diff={stats.concurrent_aw_br_diff}"
    assert stats.concurrent_ar_bw_diff >= 30, f"concurrent_ar_bw_diff={stats.concurrent_ar_bw_diff}"

    assert stats.b2b_ww >= 20, f"b2b_ww={stats.b2b_ww}"
    assert stats.b2b_rw >= 20, f"b2b_rw={stats.b2b_rw}"
    assert stats.b2b_rr >= 20, f"b2b_rr={stats.b2b_rr}"
    assert stats.b2b_wr >= 20, f"b2b_wr={stats.b2b_wr}"
    assert stats.wait_stalls_seen >= 50, f"wait_stalls_seen={stats.wait_stalls_seen}"
    assert stats.decoy_addr_changes >= 20, f"decoy_addr_changes={stats.decoy_addr_changes}"
    assert stats.csr_reads >= 40 and stats.csr_writes >= 40
    assert stats.unmapped_reads >= 20 and stats.unmapped_writes >= 20
    assert stats.misaligned_reads >= 20 and stats.misaligned_writes >= 20
    assert stats.midrun_resets >= 2 and stats.writes_blocked_by_reset >= 4

    if topology == "mixed_interleaved":
        assert stats.fifo_writes >= 20, f"fifo_writes={stats.fifo_writes}"
        assert stats.fifo_reads >= 20, f"fifo_reads={stats.fifo_reads}"
        assert stats.fifo_wready_stalls >= 1, f"fifo_wready_stalls={stats.fifo_wready_stalls}"
        assert stats.status_roc_clears >= 5, f"status_roc_clears={stats.status_roc_clears}"


# ===========================================================================
# Topology A: mixed_interleaved randomized scoreboard & stress tests
# ===========================================================================


@cocotb.test()
async def test_rand_mixed_interleaved_scoreboard(dut) -> None:
    """Seeded >=2,000-cycle concurrent dual-port scoreboard on mixed_interleaved."""
    seed = _rand_seed()
    cycles = _rand_cycles()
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

    try:
        rams = [
            RamModel("SAMPLE_RAM", MIXED_SAMPLE_BASE, MIXED_SAMPLE_DEPTH, sample_b),
            RamModel("CONFIG_RAM", MIXED_CONFIG_BASE, MIXED_CONFIG_DEPTH, config_b),
        ]
        engine = DualPortScoreboardEngine(
            dut,
            topology="mixed_interleaved",
            seed=seed,
            reset_mode=rst_mode,
            rams=rams,
            read_filler=MIXED_READ_FILLER,
            ctrl_addr=MIXED_CTRL_ADDR,
            ctrl_reset=MIXED_CTRL_RESET,
            ctrl_mask=MIXED_CTRL_MASK,
            status_addr=MIXED_STATUS_ADDR,
            fifo_addr=MIXED_FIFO_ADDR,
            unmapped_addrs=[0x0008, 0x000C, 0x0FFC, 0x2004, 0x2FFC, 0x3400, 0x3404, 0x7FFC, 0xFFFC],
            misaligned_addrs=[0x0001, 0x0002, 0x0003, 0x1001, 0x1002, 0x1003, 0x1FFD, 0x2001, 0x3001, 0x3003],
        )
        stats = await engine.run(cycles)
        _assert_coverage(stats, "mixed_interleaved", rams)
        await engine.verify_full_memory_coherence(amm)
        monitor.check()
    finally:
        monitor.stop()


@cocotb.test()
async def test_stress_mixed_interleaved_edges(dut) -> None:
    """Directed edge-case stress: heavy back-to-back R/W, mid-FIFO-read reset, and Port B during reset."""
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

    try:
        # 1. Seed both RAMs with known patterns at boundaries
        await amm.write_burst(
            [
                (MIXED_SAMPLE_BASE + 0, 0x11223344, 0xF),
                (MIXED_SAMPLE_BASE + 4 * 1023, 0x55667788, 0xF),
                (MIXED_CONFIG_BASE + 0, 0x99AABBCC, 0xF),
                (MIXED_CONFIG_BASE + 4 * 255, 0xDDEEFF00, 0xF),
                (MIXED_CTRL_ADDR, 0xCAFEBAB1, 0xF),
            ]
        )

        # 2. Rapid back-to-back read -> partial-BE write to SAME word across waitrequest=1
        #    Verifies write fires ONCE after waitrequest drops and doesn't corrupt read data.
        rdata, rlat, wwaits = await amm.read_then_write_back_to_back(
            MIXED_SAMPLE_BASE + 0,
            MIXED_SAMPLE_BASE + 0,
            0xAABBCCDD,
            write_be=0x5,  # bytes 0 and 2 only -> 0x11BB33DD
        )
        assert rlat == 1 and rdata == 0x11223344
        assert wwaits == 1
        got_after, _ = await amm.read(MIXED_SAMPLE_BASE + 0)
        assert got_after == apply_be(0x11223344, 0xAABBCCDD, 0x5)

        # 3. Mid-FIFO-read runtime reset while Port B actively writes CONFIG_RAM
        active_rst = reset_active_level(rst_mode)
        inactive_rst = 1 - active_rst

        # Issue a FIFO read (FIFO responder does NOT respond -> stalls indefinitely until reset)
        await FallingEdge(dut.clk)
        dut.address.value = MIXED_FIFO_ADDR
        dut.read.value = 1
        dut.write.value = 0
        await RisingEdge(dut.clk)
        await FallingEdge(dut.clk)
        dut.read.value = 0
        assert int(dut.waitrequest.value) == 1, "FIFO read should hold waitrequest=1 while pending"
        assert int(dut.readdatavalid.value) == 0

        # Assert reset mid-FIFO-read AND simultaneously drive Port A write to SAMPLE_RAM[1023]
        # (must be blocked) AND Port B write to CONFIG_RAM[0] (must succeed!).
        dut.rst.value = active_rst
        dut.address.value = MIXED_SAMPLE_BASE + 4 * 1023
        dut.writedata.value = 0xDEAD0000
        dut.byteenable.value = 0xF
        dut.write.value = 1
        config_b.drive_write(0, 0x12349876)
        await Timer(2, unit="ns")
        assert int(dut.waitrequest.value) == 1
        assert int(dut.readdatavalid.value) == 0
        await RisingEdge(dut.clk)
        await FallingEdge(dut.clk)

        # Release reset and idle Port B
        dut.rst.value = inactive_rst
        dut.write.value = 0
        config_b.idle()
        await RisingEdge(dut.clk)
        await assert_no_spurious_rvalid(dut, cycles=3)

        # Verify:
        # - CTRL reset back to default
        # - SAMPLE_RAM[1023] preserved (Port A write during reset was blocked!)
        # - CONFIG_RAM[0] updated by Port B during reset!
        assert (await amm.read(MIXED_CTRL_ADDR))[0] == MIXED_CTRL_RESET
        assert (await amm.read(MIXED_SAMPLE_BASE + 4 * 1023))[0] == 0x55667788
        assert (await amm.read(MIXED_CONFIG_BASE + 0))[0] == 0x12349876
        assert await config_b.read(0) == 0x12349876

        # 4. Back-to-back alternating read sequence hitting RAM0 -> CTRL -> RAM1 -> unmapped -> misaligned
        seq = [
            MIXED_SAMPLE_BASE + 4 * 1023,
            MIXED_CTRL_ADDR,
            MIXED_CONFIG_BASE + 0,
            0x2FFC,
            MIXED_SAMPLE_BASE + 2,  # misaligned inside SAMPLE_RAM
            MIXED_CONFIG_BASE + 4 * 255,
        ]
        expected_seq = [
            0x55667788,
            MIXED_CTRL_RESET,
            0x12349876,
            MIXED_READ_FILLER,
            MIXED_READ_FILLER,
            0xDDEEFF00,
        ]
        results = await amm.read_sequence_back_to_back(seq)
        for idx, ((got, lat, wait), exp) in enumerate(zip(results, expected_seq)):
            assert lat == 1, f"seq[{idx}] lat={lat} != 1"
            assert got == exp, f"seq[{idx}] got=0x{got:08X}, expected=0x{exp:08X}"
            if idx > 0:
                assert wait == 1, f"seq[{idx}] expected 1 wait cycle behind prior read, got {wait}"

        monitor.check()
    finally:
        monitor.stop()


# ===========================================================================
# Topology B: adjacent_and_unaligned_base randomized scoreboard & stress tests
# ===========================================================================


@cocotb.test()
async def test_rand_adjacent_unaligned_scoreboard(dut) -> None:
    """Seeded >=2,000-cycle concurrent dual-port scoreboard on adjacent_and_unaligned_base."""
    seed = _rand_seed()
    cycles = _rand_cycles()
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

    try:
        rams = [
            RamModel("ODD_RAM", ADJ_ODD_BASE, ADJ_ODD_DEPTH, odd_b),
            RamModel("TINY_RAM", ADJ_TINY_BASE, ADJ_TINY_DEPTH, tiny_b),
        ]
        engine = DualPortScoreboardEngine(
            dut,
            topology="adjacent_and_unaligned_base",
            seed=seed,
            reset_mode=rst_mode,
            rams=rams,
            read_filler=ADJ_READ_FILLER,
            ctrl_addr=ADJ_CTRL_ADDR,
            ctrl_reset=ADJ_CTRL_RESET,
            ctrl_mask=ADJ_CTRL_MASK,
            status_addr=ADJ_STATUS_ADDR,
            fifo_addr=None,
            unmapped_addrs=[0x04BC, 0x04C0, 0x0500, 0x07FC, 0x0800, 0x0804, 0x1000, 0xFFFC],
            misaligned_addrs=[0x0001, 0x0005, 0x0006, 0x0007, 0x04B1, 0x04B2, 0x04B3, 0x04B5, 0x04B6, 0x04B9],
        )
        stats = await engine.run(cycles)
        _assert_coverage(stats, "adjacent_and_unaligned_base", rams)
        await engine.verify_full_memory_coherence(amm)
        monitor.check()
    finally:
        monitor.stop()


@cocotb.test()
async def test_stress_adjacent_unaligned_edges(dut) -> None:
    """Directed edge-case stress: TINY_RAM (depth=1) ping-pong, ODD_RAM[299]/TINY_RAM/STATUS seam."""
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

    try:
        # 1. Hammer the exact seam: CTRL (0x0000) | ODD_RAM[0] (0x0004) |
        #    ODD_RAM[299] (0x04B0) | TINY_RAM[0] (0x04B4) | STATUS (0x04B8) | OOB (0x04BC, 0x0800)
        await amm.write_burst(
            [
                (ADJ_CTRL_ADDR, 0x1, 0xF),
                (ADJ_ODD_BASE + 0, 0x1000_0001, 0xF),
                (ADJ_ODD_BASE + 4 * 299, 0x2000_0299, 0xF),
                (ADJ_TINY_BASE, 0x3000_0000, 0xF),
                (0x04BC, 0xFFFF_FFFF, 0xF),  # OOB right after STATUS
                (0x0800, 0xEEEE_EEEE, 0xF),  # power-of-two alias candidate of ODD_RAM
            ]
        )

        # Back-to-back read sweep across the seam
        seam_addrs = [
            ADJ_CTRL_ADDR,
            ADJ_ODD_BASE + 0,
            ADJ_ODD_BASE + 4 * 299,
            ADJ_TINY_BASE,
            ADJ_STATUS_ADDR,
            0x04BC,
            0x04B5,  # misaligned inside TINY_RAM
            0x0800,
        ]
        seam_expected = [
            0x1,
            0x1000_0001,
            0x2000_0299,
            0x3000_0000,
            0x1,
            ADJ_READ_FILLER,
            ADJ_READ_FILLER,
            ADJ_READ_FILLER,
        ]
        results = await amm.read_sequence_back_to_back(seam_addrs)
        for idx, ((got, lat, _), exp) in enumerate(zip(results, seam_expected)):
            assert lat == 1
            assert got == exp, f"seam[{idx}] addr=0x{seam_addrs[idx]:04X}: got=0x{got:08X}, exp=0x{exp:08X}"

        # 2. Rapid alternating Port A <-> Port B ownership handoff on TINY_RAM (depth=1)
        #    with all 16 byte enables and simultaneous same-address reads
        tiny_val = 0x3000_0000
        for step in range(32):
            if step % 2 == 0:
                be = step % 16
                new_word = (0xA500_0000 ^ (step * 0x0102_0304)) & MASK32
                await amm.write(ADJ_TINY_BASE, new_word, be=be)
                tiny_val = apply_be(tiny_val, new_word, be)
                assert await tiny_b.read(0) == tiny_val
            else:
                new_word = (0x5A00_0000 ^ (step * 0x0403_0201)) & MASK32
                await tiny_b.write(0, new_word)
                tiny_val = new_word
                got, lat = await amm.read(ADJ_TINY_BASE, change_addr_after_accept=ADJ_ODD_BASE + 4 * 299)
                assert lat == 1 and got == tiny_val

            # Simultaneous same-address read on TINY_RAM[0] from Port A & Port B
            await FallingEdge(dut.clk)
            dut.address.value = ADJ_TINY_BASE
            dut.read.value = 1
            dut.write.value = 0
            tiny_b.drive_read(0)
            await RisingEdge(dut.clk)
            await FallingEdge(dut.clk)
            dut.read.value = 0
            assert int(dut.readdatavalid.value) == 1
            assert int(dut.readdata.value) == tiny_val
            assert int(tiny_b.rdata.value) == tiny_val
            await RisingEdge(dut.clk)

        # Ensure ODD_RAM[299] was never touched by TINY_RAM hammering
        assert await odd_b.read(299) == 0x2000_0299
        assert (await amm.read(ADJ_ODD_BASE + 4 * 299))[0] == 0x2000_0299

        monitor.check()
    finally:
        monitor.stop()
