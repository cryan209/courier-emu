"""Build and bind the non-JIT x86 interpreter's guarded execution loop."""
from __future__ import annotations
from collections import Counter
import importlib.util
import sysconfig
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from .x86_interpreter import Uc, UC_X86_REG_AX, UC_X86_REG_CS, UC_X86_REG_IP

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "native" / "x86_interpreter.cpp"
LIBRARY = ROOT / ".build" / ("_x86_native" + sysconfig.get_config_var("EXT_SUFFIX"))

# Matches RunnerField in the extension. Pass these interned keys rather than
# constructing host/poll argument tuples and buffer argument lists every batch.
_RUN_CPU_FIELDS = (
    'regs', 'memory', 'native_host_io', 'native_host_base', 'retired', 'native_poll',
    '_clock_callback', '_clock_next', '_clock_period', 'native_mmio_callback',
    'native_mmio_batch', 'native_before_run', 'native_after_run', 'native_int_mode',
    'guard', 'fast_out', 'io_events', 'int_counts', 'mmio_events', 'run', '_legacy_run',
    'native_after_run_gate',
)


def build_library():
    if not LIBRARY.exists() or LIBRARY.stat().st_mtime_ns < SOURCE.stat().st_mtime_ns:
        LIBRARY.parent.mkdir(exist_ok=True)
        # Concurrent workers must never load a half-written shared library.
        fd, name = tempfile.mkstemp(dir=LIBRARY.parent, suffix=LIBRARY.suffix)
        os.close(fd)
        try:
            subprocess.run(["c++", "-std=c++17", "-O3", "-Wall", "-Wextra",
                            *(["-bundle", "-undefined", "dynamic_lookup"] if sys.platform == "darwin" else ["-shared", "-fPIC"]),
                            "-I", sysconfig.get_path("include"),
                            str(SOURCE), "-o", name], check=True, capture_output=True)
            os.replace(name, LIBRARY)
        finally:
            if os.path.exists(name):
                os.unlink(name)
    return LIBRARY


class NativeInterpreter:
    def __init__(self, cpu):
        spec = importlib.util.spec_from_file_location("_x86_native", build_library())
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.run = self._legacy_run = module.run
        self._run_cpu = (
            getattr(module, 'run_cpu', None)
            if os.environ.get('COURIER_X86_NATIVE_WRAPPER', '1') != '0'
            and type(cpu) is Uc and type(self) is NativeInterpreter
            and getattr(cpu, 'native_after_run_gate', None) is not None else None)
        self._inject_interrupt = module.inject_interrupt
        self._dispatch_board_irq = getattr(module, "dispatch_board_irq", None)
        self._dispatch_board_irq_redirect = getattr(module, "dispatch_board_irq_redirect", None)
        self.guard = bytearray(len(cpu.memory))
        self.signature = None
        self.retired = 0
        self.batches = 0
        self.zero_batches = 0
        self.profile = os.environ.get("COURIER_X86_PROFILE", "0") == "1"
        if self.profile:
            import atexit, json
            atexit.register(lambda: open(os.environ["COURIER_X86_PROFILE_OUT"] + str(os.getpid()), "w").write(json.dumps(
                {"batches": self.batches, "retired": self.retired, "zero": self.zero_batches,
                 "exits": [[list(k), v] for k, v in self.exits.most_common(60)]})) if os.environ.get("COURIER_X86_PROFILE_OUT") else None)
        self.exits = Counter()
        self.handled_io = False
        self.poll_code = 0
        self.fast_out = bytearray(65536)
        for port in cpu._native_fast_out_ports:
            self.fast_out[port] = 1
        for port in cpu._native_fast_out_byte_ports:
            self.fast_out[port] = 2
        for port in getattr(cpu, "_native_neutral_out_ports", ()):
            self.fast_out[port] |= 4
        self.io_events = bytearray(65536 * 4)
        # One batch retires at most 65536 instructions of at most 8 writes each.
        self.mmio_events = bytearray(8 * 8 * 65536)
        self.int_counts = bytearray(256 * 4)
        self.out_batch_callback = cpu._native_out_batch_callback

    def statistics(self):
        return {"native_retired": self.retired, "batches": self.batches,
                "zero_batches": self.zero_batches,
                "instructions_per_batch": self.retired / max(1, self.batches),
                "exits": self.exits.most_common(20)}

    def take_interrupt_counts(self):
        """Software INTs retired natively since the last call, by vector."""
        counts = {
            vector: int.from_bytes(self.int_counts[vector * 4:vector * 4 + 4], "little")
            for vector in range(256)
        }
        self.int_counts[:] = bytes(len(self.int_counts))
        return {vector: count for vector, count in counts.items() if count}

    def inject_interrupt(self, cpu, vector):
        return bool(self._inject_interrupt(cpu.regs, cpu.memory, vector))

    def dispatch_board_irq(self, cpu, vector, *, require_redirect=False):
        """Guarded 80186 board entry; None leaves state untouched for Python."""
        if type(cpu) is not Uc or cpu.profile != "186eb":
            return None
        if require_redirect:
            if self._dispatch_board_irq_redirect is None:
                return None
            return self._dispatch_board_irq_redirect(cpu.regs, cpu.memory, cpu.mapped,
                    cpu._read_hooks, cpu._write_hooks, vector, True)
        if self._dispatch_board_irq is None:
            return None
        return self._dispatch_board_irq(cpu.regs, cpu.memory, cpu.mapped,
                                        cpu._read_hooks, cpu._write_hooks, vector)

    def execute(self, cpu, count):
        signature = (len(cpu.mapped), len(cpu.hooks), cpu.native_mmio_batch)
        if signature != self.signature:
            self.guard[:] = bytes(len(self.guard))
            for first, last, perms in cpu.mapped:
                for bit in (1, 2):
                    if perms & bit:
                        self.guard[first:last] = self.guard[first:last].translate(bytes(v | bit for v in range(256)))
            for hooks, bit in ((cpu._code_hooks, 8), (cpu._read_hooks, 16), (cpu._write_hooks, 32)):
                for _, _, first, last in hooks:
                    if not last:
                        first, last = 0, len(self.guard) - 1
                    first, last = max(0, first), min(len(self.guard) - 1, last)
                    self.guard[first:last+1] = self.guard[first:last+1].translate(bytes(v | bit for v in range(256)))
            for first, last in cpu.native_mmio_batch:
                # Writes the harness replays later (see the engine's guard bit 64).
                for address in range(first, last + 1):
                    self.guard[address] |= 64
            self.signature = signature
        if self._run_cpu is not None:
            (done, reason, direction, port, size, value, event_count, poll_next,
             poll_code, mmio_count, polling) = self._run_cpu(cpu, self, count, _RUN_CPU_FIELDS)
        else:
            host_io = ()
            polling = False
            if cpu.native_host_io is not None:
                # The instruction count a port model sees is the harness's own:
                # its base plus everything retired before this batch.
                host_io = (*cpu.native_host_io, cpu.native_host_base + cpu.retired)
                if cpu.native_poll is not None and cpu._clock_callback is not None:
                    polling = True
                    host_io += (*cpu.native_poll, (cpu.retired, cpu._clock_next, cpu._clock_period))
            batching = cpu.native_mmio_callback is not None and cpu.native_mmio_batch
            if batching:
                host_io = (*host_io, *((None,) * (7 - len(host_io))), self.mmio_events)
            if cpu.native_before_run is not None:
                cpu.native_before_run()
            done, reason, direction, port, size, value, event_count, poll_next, poll_code, mmio_count = self.run(
                cpu.regs, cpu.memory, self.guard, self.fast_out, self.io_events, count,
                cpu.native_int_mode, self.int_counts, *host_io,
            )
            if cpu.native_after_run is not None:
                # Before anything else in Python sees the state a native poll kept.
                cpu.native_after_run()
        self.poll_code = poll_code
        if polling and poll_next != cpu._clock_next:
            # Polls the engine ran itself: the next one falls due later.
            cpu._clock_next = poll_next
        self.handled_io = reason == 8
        self.batches += 1
        self.zero_batches += done == 0
        if self.profile and reason:
            pc = cpu._physical(cpu.regs[UC_X86_REG_CS], cpu.regs[UC_X86_REG_IP])
            names = ("budget", "unsupported", "boundary", "read-watch", "write-watch",
                     "wide-registers", "code-hook", "system", "io", "poll")
            self.exits[(names[reason], hex(pc), hex(cpu.memory[pc]))] += 1
        if event_count and self.out_batch_callback is not None:
            self.out_batch_callback(memoryview(self.io_events), event_count)
        if mmio_count:
            # The replayed handlers see the clock where the batch left it.
            original_retired = cpu.retired
            cpu.retired += done
            try:
                cpu.native_mmio_callback(memoryview(self.mmio_events), mmio_count)
            finally:
                cpu.retired = original_retired
        if self.handled_io:
            # Publish the progress preceding this I/O instruction while its
            # callback runs. Device hooks use the retired count to synchronize
            # timers and the DSP at the exact instruction boundary.
            original_retired = cpu.retired
            cpu.retired += done
            try:
                if direction == 1:
                    answer = cpu._io(1, port, size)
                    if size == 1:
                        cpu.regs[UC_X86_REG_AX] = (
                            cpu.regs[UC_X86_REG_AX] & ~0xFF
                        ) | (answer & 0xFF)
                    else:
                        cpu.reg_write(UC_X86_REG_AX, answer)
                else:
                    cpu._io(2, port, size, value)
            finally:
                cpu.retired = original_retired
            done += 1
            if cpu.native_after_io is not None and (
                    cpu.native_after_io_ports is None
                    or cpu.native_after_io_ports[port]):
                cpu.native_after_io()
        self.retired += done
        return done
