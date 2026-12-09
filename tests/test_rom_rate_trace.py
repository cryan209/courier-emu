from pathlib import Path
from types import SimpleNamespace

import pytest

from courier_emu.rom_rate_trace import (BIT_PC, BIT_SIGNATURE, TRACE_SIGNATURES, TX_BIT_CAPTURE,
                                        TX_DEQUEUE_CAPTURE, TX_QUEUE_CAPTURE, QUALITY_PC, RomRateTrace,
                                        resolve_host_dispatch)
from tests.test_rom_link_errors import fixture


class ReadOnlyCore:
    def __init__(self):
        self.frame = 0
        self.signature = BIT_SIGNATURE

    def codec_state(self):
        return dict(frames_clocked=self.frame, sample_rate=9600.0)

    def program(self, address):
        return self.signature[address - BIT_PC] if BIT_PC <= address < BIT_PC + len(self.signature) else 0

    def state(self):
        return dict(pc=BIT_PC)

    def data(self, address):
        return address

    def pc_captures(self):
        return [[self.frame, self.frame * 100, 0, 6, 0, 0x7e, 8]]

    def io_events(self, **kwargs):
        return []


def setup(engine='interpreter', limit=4):
    m, api = fixture(engine)
    for pc, signature in TRACE_SIGNATURES.items():
        m.uc.mem_write(pc, signature)
    core = ReadOnlyCore()
    m.dsp_bridge = SimpleNamespace(core=core, line=SimpleNamespace(frames=100))
    m.uc.reg_write(api.UC_X86_REG_BX, 12)
    return m, api, core, RomRateTrace(m, limit=limit)


@pytest.mark.parametrize('engine', ['interpreter', 'unicorn'])
def test_original_instruction_is_observed_without_changing_guest_state(engine):
    m, api, core, trace = setup(engine)
    m.uc.reg_write(api.UC_X86_REG_CS, 0x9000)
    m.uc.emu_start(0x94041, 0x94044, count=1)
    assert m.uc.reg_read(api.UC_X86_REG_AX) == 0x54
    assert m.uc.reg_read(api.UC_X86_REG_BX) == 12
    event, = trace.events
    assert event['data'] == 12
    assert event['snapshots'][0]['signature_verified']
    core.frame = 47
    trace.sample()
    assert len(event['snapshots']) == 1
    core.frame = 48
    trace.sample()
    assert len(event['snapshots']) == 2
    core.frame = 1920
    trace.sample()
    assert event['capture_complete']
    # Reporting must never read the closed core.
    core.codec_state = lambda: pytest.fail('read of closed core')
    assert trace.status()['events'] == [event]


@pytest.mark.parametrize('clocked,unit', [(True, 'line_samples'), (False, 'codec_samples')])
def test_preroll_and_request_record_adc_queue_units(clocked, unit):
    m, _, core, trace = setup()
    m.dsp_bridge._clocked_line_input = lambda: clocked
    core.codec_state = lambda: dict(frames_clocked=core.frame, sample_rate=9600,
                                    codec_rx_size=29, rx_empty_frames=17)
    trace.sample()
    core.frame += 48
    trace.on_code(m.uc, 0x94041, 3, None)
    event, = trace.events
    expected = dict(sample_rate=9600, pending=29, empty_frames=17, pending_unit=unit)
    assert event['pre_request_bit_snapshots'][0]['codec_rx'] == expected
    assert event['snapshots'][0]['codec_rx'] == expected


def test_opt_in_native_recognizer_ring_is_retained_in_request_epoch():
    m, _, core, trace = setup()
    m.dsp_bridge._dsp_trace_range = (0xf7cd, 0xf854)
    m.dsp_bridge.dsp_write_watch = 0x0360
    core.state = lambda: dict(pc=BIT_PC, instructions=core.frame * 100)
    stores = [dict(address=0x360, instruction=n) for n in (50, 150, 200000)]
    core.data_events = lambda: stores
    core.pc_trace = lambda: [dict(pc=0xf80e, op=0x9003, acc=0)]
    core.frame = 1
    trace.on_code(m.uc, 0x94041, 3, None)
    core.frame += 1920
    trace.sample()
    captured = trace.events[0]['native_recognizer']
    assert captured['start_instruction'] == 100
    assert captured['end_instruction'] == 192100
    assert captured['writes'] == [stores[1]]
    assert captured['pc_trace'] == core.pc_trace()


def test_unknown_bit_signature_is_not_decoded_and_requests_are_bounded():
    m, api, core, trace = setup(limit=1)
    core.signature = (0,) * len(BIT_SIGNATURE)
    for _ in range(5):
        trace.on_code(m.uc, 0x94041, 3, None)
    assert trace.counts == {'rate_request': 5, 'requests_dropped_at_limit': 4}
    assert trace.events[0]['snapshots'][0]['rows'] == []
    assert not trace.events[0]['snapshots'][0]['signature_verified']


@pytest.mark.parametrize('source,profile', [('tx', TX_BIT_CAPTURE), ('tx_queue', TX_QUEUE_CAPTURE),
                                            ('tx_dequeue', TX_DEQUEUE_CAPTURE)])
def test_tx_profile_checks_its_signature_not_the_rx_entry(source, profile):
    m, _, core, _ = setup()
    m.dsp_bridge.rate_bit_source = source
    trace = RomRateTrace(m)
    trace.on_code(m.uc, 0x94041, 3, None)
    assert trace.events[0]['snapshots'][0]['rows'] == []  # Only the RX signature was loaded.
    pc, signature_pc, words, cells, dp = profile
    core.program = lambda a: words[a - signature_pc] if signature_pc <= a < signature_pc + len(words) else 0
    row = [1, 100, 0, dp, 0, 0x7e, 8]
    core.pc_captures = lambda: [row]
    trace.on_code(m.uc, 0x94041, 3, None)
    status = trace.status()
    assert (status['bit_source'], status['bit_pc'], status['bit_addresses']) == (source, pc, list(cells))
    assert trace.events[-1]['snapshots'][0]['rows'] == [row]


def test_mixer_captures_only_bounded_same_core_dac_samples():
    m, _, core, _ = setup()
    m.dsp_bridge.rate_bit_source = 'tx_mixer'
    trace = RomRateTrace(m)
    core.line_tx_writes = lambda: 3000 + core.frame
    core.line_tx_samples = lambda start: [0] * (core.line_tx_writes() - start)
    core.line_tx_clock_events = lambda: [(0, 9600.0)]
    trace.on_code(m.uc, 0x94041, 3, None)
    core.frame = 1920
    trace.sample()
    event, = trace.events
    assert event['native_dac_request_index'] == 3000
    dac = event['native_dac_capture']
    assert (dac['start'], dac['end'], len(dac['samples'])) == (1848, 4920, 3072)
    assert event['capture_complete']


@pytest.mark.parametrize('source,signature_pc,words', [
    ('rx', BIT_PC, BIT_SIGNATURE), ('tx', TX_BIT_CAPTURE[1], TX_BIT_CAPTURE[2]),
])
def test_bit_preroll_is_bounded_and_does_not_survive_core_replacement(source, signature_pc, words):
    m, _, core, _ = setup()
    m.dsp_bridge.rate_bit_source = source

    def install_signature(core):
        core.program = lambda a: words[a - signature_pc] if signature_pc <= a < signature_pc + len(words) else 0

    install_signature(core)
    trace = RomRateTrace(m)
    for i in range(25):
        core.frame = i * 48
        trace.sample()
    assert len(trace._bit_history) == 16
    new_core = ReadOnlyCore()
    install_signature(new_core)
    m.dsp_bridge.core = new_core
    trace.sample()
    trace.on_code(m.uc, 0x94041, 3, None)
    history = trace.events[0]['pre_request_bit_snapshots']
    assert len(history) == 1 and history[0]['codec_frame'] == 0
    assert history[0]['signature_verified']


def test_core_replacement_ends_capture_without_reading_old_core():
    m, api, core, trace = setup()
    trace.on_code(m.uc, 0x94041, 3, None)
    core.codec_state = lambda: pytest.fail('read of replaced core')
    m.dsp_bridge.core = ReadOnlyCore()
    trace.sample()
    assert trace.events[0]['core_changed']


@pytest.mark.parametrize('engine', ['interpreter', 'unicorn'])
def test_quality_feedback_observes_recommendation_before_original_store(engine):
    m, api, core, trace = setup(engine)
    m.uc.reg_write(api.UC_X86_REG_CS, 0x9000)
    m.uc.reg_write(api.UC_X86_REG_AX, 12)
    m.uc.mem_write(0xa17, b'\x0e')
    m.uc.mem_write(0x2b4, b'\x0d')
    m.uc.emu_start(QUALITY_PC, QUALITY_PC + 3, count=1)
    report, = trace.quality_reports
    assert report['recommended_index'] == 12
    assert report['cpu_cells']['02b4'] == 13
    assert report['cpu_cells']['0a17'] == 14
    assert bytes(m.uc.mem_read(0xa17, 1)) == b'\x0c'
    assert trace.events == []
    assert trace.pending is None


def test_quality_feedback_is_bounded_and_excludes_wrong_segment_and_offline():
    m, api, core, trace = setup()
    m.online_mode = False
    trace.on_code(m.uc, QUALITY_PC, 3, None)
    m.online_mode = True
    m.uc.reg_write(api.UC_X86_REG_DS, 1)
    trace.on_code(m.uc, QUALITY_PC, 3, None)
    assert trace.quality_reports == []
    m.uc.reg_write(api.UC_X86_REG_DS, 0)
    for _ in range(260):
        trace.on_code(m.uc, QUALITY_PC, 3, None)
    assert len(trace.quality_reports) == 256
    assert trace.counts['quality_report'] == 260
    assert trace.counts['quality_reports_dropped_at_limit'] == 4


def test_unknown_rom_fails_closed():
    m, api, core, trace = setup()
    m.uc.mem_write(0x94041, b'\0')
    with pytest.raises(ValueError, match='unsupported analog ROM rate signature'):
        RomRateTrace(m)


def test_saved_live_dispatch_resolves_rate_handler_not_the_wrong_table_noop():
    files = list(Path('artifacts/imodem-rate-trigger-quality/analog-dsp').glob('*/analog-dsp-program.bin'))
    if not files:
        pytest.skip('optional live DSP program capture')
    data = files[0].read_bytes()
    core = SimpleNamespace(program=lambda a: int.from_bytes(data[2 * a:2 * a + 2], 'little'))
    dispatch = resolve_host_dispatch(core, 0x54)
    assert dispatch['signature_verified']
    assert dispatch['table_base'] == 0x83e9
    assert dispatch['handler'] == 0xa456
    assert dispatch['handler_words'] == [0xbf09, 0x039f, 0x4880, 0xe100,
                                         0xe9a0, 0x4980, 0xe100, 0xf7d8]


def test_dispatch_resolution_rejects_unknown_and_ambiguous_selectors():
    assert not resolve_host_dispatch(ReadOnlyCore(), 0x54)['signature_verified']
    with pytest.raises(ValueError, match='host tag'):
        resolve_host_dispatch(ReadOnlyCore(), 0x80)
    memory = {}
    for pc in (0x8380, 0x83a0):
        memory.update({pc + i: word for i, word in enumerate(
            [0x697d, 0xba7f, 0xef04, 0xbf90, 0x8468, 0xa67c, 0x107c, 0xbe20])})
    core = SimpleNamespace(program=lambda address: memory.get(address, 0))
    assert resolve_host_dispatch(core, 0x54) == dict(signature_verified=False, selector_matches=2)


def test_signatures_match_the_unmodified_403_capture():
    from courier_emu.rom import CourierRom
    path = Path('dumps/courier-board-21210-capture-403/courier-board.rom')
    if not path.exists():
        pytest.skip('optional original ROM')
    rom = CourierRom.load(path)
    for pc, signature in TRACE_SIGNATURES.items():
        assert rom.at(pc, len(signature)) == signature
    origin, resident = rom.dsp_program_segments()[0]
    memory = {origin + i // 2: int.from_bytes(resident[i:i + 2], 'little')
              for i in range(0, len(resident), 2)}
    dispatch = resolve_host_dispatch(SimpleNamespace(program=lambda a: memory.get(a, 0)), 0x54)
    assert dispatch['signature_verified']
    assert dispatch['table_base'] == 0x83e9
    assert dispatch['table_entry'] == 0x843d
    assert dispatch['handler'] == 0xa456
    # 8401 belongs to a different resident; it falsely labels tag 54 a no-op here.
    assert memory[0x8401 + 0x54] == 0x8211
    assert memory[0x8211] == 0xef00
    offset = 2 * (BIT_PC - origin)
    assert resident[offset:offset + 2 * len(BIT_SIGNATURE)] == b''.join(
        word.to_bytes(2, 'little') for word in BIT_SIGNATURE)
    _, tx_signature_pc, tx_signature, _, _ = TX_BIT_CAPTURE
    assert tuple(memory[tx_signature_pc + i] for i in range(len(tx_signature))) == tx_signature
