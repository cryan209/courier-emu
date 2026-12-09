"""Bounded, read-only 403 bit snapshots around native rate requests.

Only enabled by the existing opt-in LAPM trace. Times are service observations,
not reconstructed wire times. Reads the bridge's existing native capture
without arming a second capture or changing guest state.
"""
from collections import Counter, deque

RATE_SIGNATURES = {
    0x94041: bytes.fromhex('b85400e831b6'),
    0x9408f: bytes.fromhex('b85400e8e3b5'),
}
QUALITY_PC = 0x93fa8
QUALITY_SIGNATURE = bytes.fromhex('a2170a813e1e02a340')
TRACE_SIGNATURES = {**RATE_SIGNATURES, QUALITY_PC: QUALITY_SIGNATURE}
CPU_CELLS = {0x225: 1, 0x238: 1, 0x2b4: 1, 0x49d: 1, 0x4f8: 1,
             0x9ac: 2, 0x9ae: 2, 0x9e8: 1, 0xa16: 1, 0xa17: 1,
             0xa21: 2, 0xa25: 2}
BIT_PC = 0x8304
BIT_SIGNATURE = (0xb16f, 0x4c80, 0xee00, 0x1026, 0xbe20)
RX_BIT_CAPTURE = (BIT_PC, BIT_PC, BIT_SIGNATURE, (0x320, 0x322), 6)
# 82B8 SACL @50 stores the unshifted formatter word; 82B9 LT @52
# takes its width on DP=7, before the RETD/SATL consumes the word.
TX_BIT_CAPTURE = (0x82b9, 0x82b8, (0x9050, 0x7352, 0xff00, 0xbe5b, 0x9055), (0x3d0, 0x3d2), 7)
# B360 observes the scrambled word and its width on the modulator ring
# append path, after B359 writes the first word and B35F advances the cursor.
TX_QUEUE_CAPTURE = (0xb360, 0xb357, (0x6e80, 0x6350, 0x9080, 0xbe1e, 0x102e,
                                    0x2052, 0xbfb0, 0x007f, 0x902e, 0xbfe3), (0x3d0, 0x3d2), 7)
# B38E is the return after loading the first ring word into ACC. Capture the
# ring itself: the next word's ADD and the alignment shift are RETD delay
# slots and aren't visible to the native PC observer.
TX_DEQUEUE_CAPTURE = (0xb38e, 0xb385, (0x732f, 0x102f, 0x627f, 0xbfb0, 0x007f, 0x902f,
                                      0x8be0, 0x6a8a, 0x8be0, 0xff00, 0x6289, 0xbe5b),
                      (0x3af, 0x3ff, 0x12, *range(0x22a, 0x232)), 7)
# B08C follows B0F6's point rotation, gain and optional scaling, before
# B0A0/B0A2 copy the I/Q pair into the pulse-shaping history.
TX_SYMBOL_CAPTURE = (0xb08c, 0xb08c, (0x1066, 0xe388, 0xb093, 0xba01, 0x9066, 0xeb88,
                                    0xb0c5, 0x411f, 0xe100, 0xb0b2),
                     (0x4b6, 0x4de, 0x3af, 0x3ae, 0x3c8, 0x006f), 7)
TX_SYMBOL_RING_CAPTURE = (*TX_SYMBOL_CAPTURE[:3], (*TX_SYMBOL_CAPTURE[3], *range(0x22a, 0x232)), 7)
# B425 joins the three polyphase-filter arms. Capture the two rounded FIR
# outputs alongside both 14-word histories and the phase discriminator.
TX_SHAPER_CAPTURE = (0xb425, 0xb425, (0x6945, 0xba02, 0x9045, 0xe7cc, 0x7744, 0x203f, 0xbf09, 0x03c2),
                     (0x3cc, 0x3fd, 0x3fe, 0x3fb, 0x3c8, 0x006f,
                      *range(0x4b6, 0x4c4), *range(0x4de, 0x4ec)), 7)
# B43D follows the carrier mix and the first output store. Also preserve
# a bounded run of native codec conversions from this same call.
TX_MIXER_CAPTURE = (0xb43d, 0xb436, (0x1e7b, 0x7043, 0x5477, 0xbe05, 0xbe1e, 0x2f0f, 0x997f, 0xbf09, 0x01f2),
                    (0x3fd, 0x3fe, 0x3ff, 0x3c2, 0x3c3, 0x3f6, 0x3f7, 0x38f, 0x3fb, 0x3c8), 7)
BIT_CAPTURES = {'rx': RX_BIT_CAPTURE, 'tx': TX_BIT_CAPTURE, 'tx_queue': TX_QUEUE_CAPTURE,
                'tx_dequeue': TX_DEQUEUE_CAPTURE, 'tx_symbol': TX_SYMBOL_CAPTURE,
                'tx_symbol_ring': TX_SYMBOL_RING_CAPTURE, 'tx_shaper': TX_SHAPER_CAPTURE,
                'tx_mixer': TX_MIXER_CAPTURE}
# Explicit paired-call diagnostic settings; no extra native hook is armed.
NATIVE_RECOGNIZER_RANGE = (0xf7cd, 0xf854)
NATIVE_RECOGNIZER_CELL = 0x0360
CELLS = (0x6f, 0x31c, 0x320, 0x322, 0x326, 0x327, 0x3c0, 0x3c2,
         0x39f, 0x3c3, 0x3c4, 0x3c8, 0x3ca, 0x3cd, 0x3e4, 0x3e7)


def resolve_host_dispatch(core, tag):
    """Resolve only the signature-checked resident selector, not a guessed table.

    LACL @7D / SUB #7F / RETC GT / ADD #base / TBLR @7C / LACC @7C /
    BACC indexes (base - 7F + tag). Resident revisions use different bases.
    Program reads are passive; ambiguous/unknown selectors fail closed.
    """
    if not 0 <= tag <= 0x7f:
        raise ValueError('host tag must be in 00..7f')
    matches = []
    for pc in range(0x8380, 0x83c0):
        if core.program(pc) != 0x697d:
            continue
        words = [core.program(pc + i) for i in range(8)]
        if words[:4] == [0x697d, 0xba7f, 0xef04, 0xbf90] and words[5:] == [0xa67c, 0x107c, 0xbe20]:
            matches.append((pc, words))
    if len(matches) != 1:
        return dict(signature_verified=False, selector_matches=len(matches))
    pc, words = matches[0]
    base = (words[4] - 0x7f) & 0xffff
    entry = (base + tag) & 0xffff
    handler = core.program(entry)
    return dict(signature_verified=True, selector_pc=pc, selector_words=words,
                table_base=base, table_entry=entry, handler=handler,
                handler_words=[core.program((handler + i) & 0xffff) for i in range(8)])


class RomRateTrace:
    def __init__(self, machine, *, limit=4):
        if limit < 1:
            raise ValueError('rate trace limit must be positive')
        self.machine, self.limit = machine, limit
        self.bit_source = getattr(getattr(machine, 'dsp_bridge', None), 'rate_bit_source', 'rx')
        self.bit_capture = BIT_CAPTURES[self.bit_source]
        self.events, self.counts = [], Counter()
        self.quality_reports = []
        self.pending = None
        self._bit_history = deque(maxlen=16)
        self._bit_history_core = None
        self._bit_history_frame = None
        if machine.cpu_engine == 'interpreter':
            from . import x86_interpreter as api
            hook = api.UC_HOOK_CODE
        else:
            from unicorn import UC_HOOK_CODE as hook
            from unicorn import x86_const as api
        self.ds, self.bx, self.ax = api.UC_X86_REG_DS, api.UC_X86_REG_BX, api.UC_X86_REG_AX
        for pc, signature in TRACE_SIGNATURES.items():
            if bytes(machine.uc.mem_read(pc, len(signature))) != signature:
                raise ValueError(f'unsupported analog ROM rate signature at {pc:05x}')
        self.hooks = [machine.uc.hook_add(hook, self.on_code, None, pc, pc)
                      for pc in TRACE_SIGNATURES]

    @staticmethod
    def codec_rx_observation(bridge, codec):
        clocked = getattr(bridge, '_clocked_line_input', None)
        return dict(sample_rate=codec['sample_rate'], pending=codec.get('codec_rx_size'),
                    empty_frames=codec.get('rx_empty_frames'),
                    pending_unit=('line_samples' if clocked() else 'codec_samples') if clocked else None)

    @staticmethod
    def cpu_cells(uc):
        return {f'{address:04x}': int.from_bytes(uc.mem_read(address, size), 'little')
                for address, size in CPU_CELLS.items()}

    def on_code(self, uc, address, size, user_data):
        if not self.machine.online_mode or uc.reg_read(self.ds) != 0:
            return
        if address == QUALITY_PC:
            self.counts['quality_report'] += 1
            if len(self.quality_reports) >= 256:
                self.counts['quality_reports_dropped_at_limit'] += 1
                return
            bridge = self.machine.dsp_bridge
            self.quality_reports.append(dict(
                pc=address, recommended_index=uc.reg_read(self.ax) & 0xff,
                cpu_instructions=self.machine.instructions,
                line_frame=bridge.line.frames if bridge and bridge.line else None,
                cpu_cells=self.cpu_cells(uc)))
            return
        self.counts['rate_request'] += 1
        if len(self.events) >= self.limit:
            self.counts['requests_dropped_at_limit'] += 1
            return
        bridge = self.machine.dsp_bridge
        if bridge is None or bridge.core is None:
            self.counts['missing_core'] += 1
            return
        core = bridge.core
        codec = core.codec_state()
        rate = codec['sample_rate']
        event = dict(pc=address, tag=0x54, data=uc.reg_read(self.bx),
                     cpu_instructions=self.machine.instructions,
                     line_frame=bridge.line.frames if bridge.line else None,
                     codec_start_frame=codec['frames_clocked'],
                     cpu_cells=self.cpu_cells(uc),
                     host_dispatch=resolve_host_dispatch(core, 0x54), snapshots=[])
        if self.bit_source == 'tx_mixer':
            event['native_dac_request_index'] = core.line_tx_writes()
        if self.bit_source == 'tx_shaper':
            # Capture the original coefficient words for independent FIR replay.
            event['shaper_coefficient_words'] = [core.program(a) for a in range(0xb4e9, 0xb513)]
        if (self._bit_history_core is core
                and self._bit_history_frame is not None and self._bit_history_frame <= codec['frames_clocked']):
            event['pre_request_bit_snapshots'] = list(self._bit_history)
        self._bit_history.clear()
        self._bit_history_core, self._bit_history_frame = None, None
        self.events.append(event)
        self.pending = dict(core=core, event=event, last=None,
                            start=codec['frames_clocked'],
                            duration=max(1, round(rate / 5)),
                            spacing=max(1, round(rate / 200)))
        self.sample()

    def _sample_bit_history(self):
        if self.events or not self.machine.online_mode:
            return
        bridge = self.machine.dsp_bridge
        core = bridge.core if bridge else None
        if core is None:
            return
        codec = core.codec_state()
        frame = codec['frames_clocked']
        last = self._bit_history_frame
        if core is not self._bit_history_core or (last is not None and frame < last):
            self._bit_history.clear()
            self._bit_history_core, self._bit_history_frame = core, None
            last = None
        if last is not None and frame - last < max(1, round(codec['sample_rate'] / 200)):
            return
        self._bit_history_frame = frame
        _, signature_pc, signature, _, _ = self.bit_capture
        actual = tuple(core.program(signature_pc + i) for i in range(len(signature)))
        verified = actual == signature
        self._bit_history.append(dict(codec_frame=frame, signature_verified=verified,
                                      codec_rx=self.codec_rx_observation(bridge, codec),
                                      rows=core.pc_captures() if verified else []))

    def sample(self):
        pending = self.pending
        if pending is None:
            self._sample_bit_history()
            return
        bridge = self.machine.dsp_bridge
        if bridge is None or bridge.core is not pending['core']:
            pending['event']['core_changed'] = True
            self.pending = None
            return
        core = bridge.core
        codec = core.codec_state()
        frame = codec['frames_clocked']
        if frame < pending['start']:
            pending['event']['codec_clock_reset'] = True
            self.pending = None
            return
        if frame >= pending['start'] + pending['duration']:
            event = pending['event']
            if self.bit_source == 'tx_mixer':
                request_index = event['native_dac_request_index']
                end = core.line_tx_writes()
                start = max(0, request_index - 1152)
                if request_index <= end <= request_index + 3000:
                    event['native_dac_capture'] = dict(start=start, end=end,
                        samples=core.line_tx_samples(start), clock_events=core.line_tx_clock_events())
            if (self.bit_source == 'rx' and getattr(bridge, '_dsp_trace_range', None) == NATIVE_RECOGNIZER_RANGE
                    and getattr(bridge, 'dsp_write_watch', None) == NATIVE_RECOGNIZER_CELL):
                # Waiting for the call to finish lets later overlay traffic
                # evict these entries. Copy only the existing bounded rings
                # while they still bracket the promotion of this DSP epoch.
                origin = event['snapshots'][0]['dsp']['instructions']
                state = core.state()
                stores = [w for w in core.data_events() if w['address'] == NATIVE_RECOGNIZER_CELL
                          and origin <= w['instruction'] < state['instructions']]
                event['native_recognizer'] = dict(start_instruction=origin, end_instruction=state['instructions'],
                    writes=stores, pc_trace=core.pc_trace())
            event['capture_complete'] = True
            self.pending = None
            return
        if pending['last'] is not None and frame - pending['last'] < pending['spacing']:
            return
        snapshots = pending['event']['snapshots']
        if len(snapshots) >= 48:
            pending['event']['snapshot_limit_reached'] = True
            self.pending = None
            return
        pending['last'] = frame
        _, signature_pc, signature, _, _ = self.bit_capture
        actual = [core.program(signature_pc + i) for i in range(len(signature))]
        verified = actual == list(signature)
        snapshots.append(dict(cpu_instructions=self.machine.instructions,
                              line_frame=bridge.line.frames if bridge.line else None,
                              codec_frame=frame, codec_rx=self.codec_rx_observation(bridge, codec),
                              dsp=core.state(),
                              dsp_cells={f'{a:04x}': core.data(a) for a in CELLS},
                              dsp_bank_history=core.io_events(limit=256, ports=tuple(range(0x56, 0x60))),
                              signature_words=actual, signature_verified=verified,
                              rows=core.pc_captures() if verified else []))

    def status(self):
        # Safe after Machine.run() closes the native core.
        pc, _, _, addresses, _ = self.bit_capture
        return dict(signature_verified=True, events=list(self.events), counts=dict(self.counts),
                    quality_reports=list(self.quality_reports), quality_report_limit=256,
                    request_limit=self.limit, snapshot_limit_per_request=48,
                    bit_source=self.bit_source, bit_pc=pc, bit_addresses=list(addresses),
                    sampling='IRQ service observations, approximately 5 ms apart for 200 ms; '
                             'overlapping native capture rows must be deduplicated by instruction')
