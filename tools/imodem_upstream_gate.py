"""Bounded, read-only I-modem HDLC bit capture for rate-handoff audits.

The default error observer retains only the last 64 descrambler calls. This
observer drains the native ring periodically instead, retaining discontinuities
explicitly so an offline decoder cannot join bits across a lost interval.
"""
from __future__ import annotations

import json

PC = 0x84D3
SIGNATURE = (0xB16F, 0x4C80, 0xEE00, 0x1026, 0xBE20, 0x7325, 0x6B20, 0x6D24)
FIELDS = ('instructions', 'cycles', 'acc', 'dp', 'carry', '006f', '0320', '0322')
# 9096 is before SACL @20. ACC is the masked descrambled result,
# while 0320 still holds the incoming scrambled group from C0B4.
DESCRAMBLER_PC = 0x9096
DESCRAMBLER_SIGNATURE = (0x6c1f, 0x6c20, 0x6e21, 0x9020, 0x6a1e, 0x621f)
# Extra cells at the same 9096 instruction, including the completed-bit
# ring, its producer/consumer cursors, and the current receive continuation.
BUFFER_CELLS = (0x0328, 0x0329, 0x032f, *range(0x0240, 0x0248))
BUFFER_FIELDS = (*FIELDS, *(f'{cell:04x}' for cell in BUFFER_CELLS))
BUFFER_READER_PC = 0xc0a6
BUFFER_READER_SIGNATURE = (0x7329, 0x1029, 0x6222, 0xbfb0, 0x007f, 0x9029, 0x8be0,
                           0x6a8a, 0x8be0, 0x6289, 0xbe5b, 0x7d80, 0x9084, 0x6e21, 0x9020)
# BD90 follows all four slicer-residual stores (BD61/6A/7F/88)
# and leads directly into their energy accumulation.
SLICER_PC = 0xbd90
SLICER_SIGNATURE = (0xbe43, 0xbe59, 0x520b, 0x520d, 0x520a, 0x520c)
SLICER_CELLS = (0x006f, 0x030b, 0x030d, 0x030a, 0x030c, 0x0328, 0x0329)
SLICER_FIELDS = (*FIELDS[:5], *(f'{cell:04x}' for cell in SLICER_CELLS))


# TX's SACL @00 / LT @02 / RETD uses DP=7. Capture the stored,
# unshifted HDLC group before the return's SATL delay slot consumes it.
TX_PC = 0x8487
TX_SIGNATURE = (0x9000, 0x7302, 0xFF00, 0xBE5B, 0x9005)
TX_FIELDS = (*FIELDS[:6], '0380', '0382')


class UpstreamGateTrace:
    def __init__(self, sink, *, max_rows=150_000, max_frames=1500, downstream=False, descrambler=False,
                 slicer=False, buffer=False):
        if sum((downstream, descrambler, slicer, buffer)) > 1:
            raise ValueError('native capture profiles are exclusive')
        self.slicer = slicer
        self.buffer = buffer
        descrambler = descrambler or buffer
        self.pc = TX_PC if downstream else DESCRAMBLER_PC if descrambler else PC
        self.signature_pc = self.pc - (2 if downstream else 3 if descrambler else 0)
        self.signature = TX_SIGNATURE if downstream else DESCRAMBLER_SIGNATURE if descrambler else SIGNATURE
        self.fields = TX_FIELDS if downstream else FIELDS
        self.cells = [0x006F, 0x0380, 0x0382] if downstream else [0x006F, 0x0320, 0x0322]
        self.gate_mask = 4 if downstream else 8
        self.dp = 7 if downstream else 6
        if buffer:
            self.fields = BUFFER_FIELDS
            self.cells.extend(BUFFER_CELLS)
        if slicer:
            self.pc = self.signature_pc = SLICER_PC
            self.signature, self.fields, self.cells = SLICER_SIGNATURE, SLICER_FIELDS, list(SLICER_CELLS)
        self.sink = sink
        self.max_rows = max_rows
        self.max_frames = max_frames
        self.core = None
        self.origin = None
        self.last = None
        self.rows = 0
        self.gaps = 0
        self.error = None
        self.done = False
        self.transitions = []
        self._gate = None
        metadata = ({'ring_reader_signature': [f'{v:04x}' for v in BUFFER_READER_SIGNATURE]}
                    if buffer else {})
        self._emit(type='header', pc=f'{self.pc:04x}', fields=self.fields,
                   signature=[f'{v:04x}' for v in self.signature],
                   max_rows=max_rows, max_frames=max_frames, **metadata)

    def _emit(self, **record):
        self.sink.write(json.dumps(record, separators=(',', ':')) + '\n')

    def sample(self, core, frame):
        if self.done:
            return
        if self.core is None:
            if tuple(core.program(self.signature_pc + i)
                     for i in range(len(self.signature))) != self.signature:
                self.error = 'unrecognized I-modem native bit-source signature'
                self.finish()
                return
            if self.buffer and tuple(core.program(BUFFER_READER_PC + i)
                                     for i in range(len(BUFFER_READER_SIGNATURE))) != BUFFER_READER_SIGNATURE:
                self.error = 'unrecognized I-modem bit-ring reader signature'
                self.finish()
                return
            core.set_pc_capture(self.pc, self.cells)
            self.core = core
            self.origin = frame
            return
        if core is not self.core:
            self.error = 'DSP core replaced during capture'
            self.finish()
            return
        rows = core.pc_captures()
        if any(len(row) != len(self.fields) for row in rows):
            self.error = 'unexpected native capture layout'
            self.finish()
            return
        if any(row[3] != self.dp or (not self.slicer and not 1 <= row[7] <= 16) for row in rows):
            self.error = 'unsupported native capture DP/count'
            self.finish()
            return
        if any(a[0] >= b[0] for a, b in zip(rows, rows[1:])):
            self.error = 'unordered native capture'
            self.finish()
            return
        if self.last is not None and rows:
            overlap = next((i for i, row in enumerate(rows) if row[0] == self.last[0]), None)
            if overlap is None:
                if rows[0][0] <= self.last[0]:
                    self.error = 'native capture clock regressed'
                    self.finish()
                    return
                self.gaps += 1
                self._emit(type='gap', frame=frame, after=self.last[0], before=rows[0][0])
            elif rows[overlap] != self.last:
                self.error = 'native capture overlap disagrees'
                self.finish()
                return
            else:
                rows = rows[overlap + 1:]
        for row in rows:
            if self.rows >= self.max_rows:
                self.finish(reason='row-limit')
                return
            gate = bool(row[5] & self.gate_mask)
            if gate != self._gate:
                self.transitions.append(dict(frame=frame, instructions=row[0],
                                             cycles=row[1], open=gate))
                self._gate = gate
            self._emit(type='bits', frame=frame, row=row)
            self.rows += 1
            self.last = list(row)
        if frame - self.origin >= self.max_frames:
            self.finish(reason='frame-limit')

    def status(self):
        return dict(pc=f'{self.pc:04x}', armed=self.core is not None, rows=self.rows,
                    gaps=self.gaps, error=self.error, done=self.done,
                    origin_frame=self.origin, transitions=self.transitions)

    def finish(self, reason='call-ended'):
        if not self.done:
            self.done = True
            self._emit(type='end', reason=reason, **self.status())
            self.sink.flush()
