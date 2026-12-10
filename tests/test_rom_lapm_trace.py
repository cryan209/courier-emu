from hashlib import sha256
from types import SimpleNamespace

import pytest

from courier_emu import x86_interpreter as api
from courier_emu.rom_lapm_trace import (LAYOUTS, RomLapmTrace, SIGNATURES,
                                       TX_403_PAYLOAD_SIGNATURES, decode_header)
from courier_emu.v120 import crc16


class Memory:
    def __init__(self):
        self.memory = bytearray(1 << 20)
        self.registers = {getattr(api, 'UC_X86_REG_' + r): 0 for r in ('CS', 'IP', 'DS', 'ES')}
        self.hooks = []
        for address, data in SIGNATURES.items():
            self.memory[address:address + len(data)] = data

    def mem_read(self, address, size):
        return bytes(self.memory[address:address + size])

    def mem_write(self, address, data):
        self.memory[address:address + len(data)] = data

    def reg_read(self, reg):
        return self.registers[reg]

    def hook_add(self, *args):
        self.hooks.append(args)
        return len(self.hooks)

    def word(self, address, value):
        self.mem_write(address, value.to_bytes(2, 'little'))


def machine():
    return SimpleNamespace(uc=Memory(), cpu_engine='interpreter', online_mode=True,
                           instructions=1000, dsp_bridge=SimpleNamespace(line=SimpleNamespace(frames=100)))


@pytest.mark.parametrize('data,expected', [
    ('03000b', {'type': 'I', 'ns': 0, 'nr': 5, 'pf': 1}),
    ('038002', {'type': 'I', 'ns': 64, 'nr': 1, 'pf': 0}),
    ('030117', {'type': 'RR', 'nr': 11, 'pf': 1}),
    ('010516', {'type': 'RNR', 'nr': 11, 'pf': 0}),
    ('030902', {'type': 'REJ', 'nr': 1, 'pf': 0}),
    ('030d03', {'type': 'SREJ', 'nr': 1, 'pf': 1}),
    ('0373', {'type': 'U', 'u_control': 0x63, 'pf': 1}),
    ('0301', {'type': 'RR', 'truncated_control': True}),
    ('0401', {'type': 'unclassified-address'}),
    ('03', {'type': 'short'}),
])
def test_decode_header(data, expected):
    decoded = decode_header(bytes.fromhex(data))
    assert all(decoded.get(k) == v for k, v in expected.items())


def test_wrapped_crc_verified_rnr_snapshot_is_read_only():
    m = machine()
    trace = RomLapmTrace(m)
    uc = m.uc
    data = bytes.fromhex('030517')
    data += ((~crc16(data)) & 0xffff).to_bytes(2, 'little')
    assert crc16(data) == 0xf0b8
    uc.word(0x3bc, len(data))
    uc.word(0x2af, 0xf0b8)
    uc.word(0x262, 0x1afe)
    uc.mem_write(0x2b3, b'\x01')
    uc.mem_write(0x1afe, data[:2])
    uc.mem_write(0x1a80, data[2:])
    before = bytes(uc.memory), dict(uc.registers)
    trace.on_code(uc, 0x907b3, 6, None)
    packet = trace.status()['packets'][0]
    assert packet['firmware_crc_valid'] and packet['ring_crc_matches_firmware']
    assert packet['decoded']['type'] == 'RNR' and packet['decoded']['nr'] == 11
    assert before == (bytes(uc.memory), uc.registers)


@pytest.mark.parametrize('samples', [40, 80, 160])
def test_default_capture_horizon_is_30_seconds_on_the_line_grid(samples):
    m = machine()
    line = m.dsp_bridge.line
    line.frame_samples = samples
    trace = RomLapmTrace(m)
    assert trace.active()
    frame_count = 240000 // samples
    assert trace.status()['window_line_frames'] == frame_count
    assert trace.status()['line_frame_samples'] == samples
    line.frames += frame_count - 1
    assert trace.active()
    line.frames += 1
    assert not trace.active()


def test_tx_stage_bounds_and_limits_are_explicit():
    m = machine()
    trace = RomLapmTrace(m, packet_limit=1, state_limit=1, window_frames=10)
    uc = m.uc
    uc.mem_write(0x2c1, b'\x03')
    uc.mem_write(0xaf5, bytes.fromhex('038002'))
    trace.on_code(uc, 0x8cb26, 5, None)
    assert trace.packets[0]['decoded']['ns'] == 64
    trace.on_code(uc, 0x8cb26, 5, None)
    assert trace.counts['packets_dropped_at_limit'] == 1
    trace.on_write(uc, 0, 0xb64, 1, 1, None)
    trace.on_write(uc, 0, 0xb65, 1, 1, None)
    assert len(trace.states) == 1 and trace.counts['states_dropped_at_limit'] == 1
    m.dsp_bridge.line.frames += 10
    trace.on_code(uc, 0x8cb26, 5, None)
    assert trace.counts['tx_staged'] == 2  # Frozen, not continuously accumulating.


@pytest.mark.parametrize('signed', [True, False])
def test_staged_i_frame_uses_original_transmit_ring_wrap_and_expected_fcs(signed):
    m = machine()
    uc = m.uc
    if signed:
        for pc, words in TX_403_PAYLOAD_SIGNATURES.items():
            uc.mem_write(pc, words)
    uc.mem_write(0x2c1, b'\x03')
    header = bytes.fromhex('037cba')
    uc.mem_write(0xaf5, header)
    uc.word(0x24e, 0xcfff)
    uc.word(0x2c2, 4)
    uc.mem_write(0xcfff, b'A')
    uc.mem_write(0xc000, b'BCD')
    trace = RomLapmTrace(m)
    trace.on_code(uc, 0x8cb26, 5, None)
    packet, = trace.packets
    if signed:
        frame = header + b'ABCD'
        fcs = (crc16(frame) ^ 0xffff).to_bytes(2, 'little')
        assert packet['staged_length_with_expected_fcs'] == len(frame)+2
        assert packet['staged_sha256_with_expected_fcs'] == sha256(frame+fcs).hexdigest()
    else:
        assert 'staged_sha256_with_expected_fcs' not in packet
    uc.word(0x2c2, 4097)
    trace.on_code(uc, 0x8cb26, 5, None)
    assert 'staged_sha256_with_expected_fcs' not in trace.packets[-1]
    assert bool(trace.packets[-1].get('invalid_tx_payload_bounds')) == signed


@pytest.mark.parametrize('native', [False, True])
def test_imodem_packet_hook_installed_from_live_clock_callback(native):
    uc = api.Uc(0, 0, profile='386ex')
    uc.native_enabled = native
    uc.mem_map(0, 1 << 20)
    layout = LAYOUTS['imodem']
    for address, signature in layout['signatures'].items():
        uc.mem_write(address, signature)
    pc = layout['tx_pcs'][0]
    uc.mem_write(pc - 3, b'\x90' * 3)
    uc.reg_write(api.UC_X86_REG_CS, (pc - 3) >> 4)
    uc.reg_write(api.UC_X86_REG_DS, layout['ram'])
    uc.reg_write(api.UC_X86_REG_ES, layout['ram'])
    base = layout['ram'] * 16
    uc.mem_write(base + layout['tx_length'], b'\x03')
    uc.mem_write(base + layout['tx_header'], bytes.fromhex('038002'))
    uc.mem_write(base + 0xca9c, bytes.fromhex('f884'))
    uc.mem_write(base + 0xca92, bytes.fromhex('0b65'))
    uc.mem_write(base + 0xe536, b'\x01')
    m = machine()
    m.uc = uc
    traces = []

    def install(_uc, _total, _user):
        if not traces:
            traces.append(RomLapmTrace(m, profile='imodem'))

    uc.instruction_clock_add(4, install)
    uc.emu_start(pc - 3, 0, count=4)
    packet, = traces[0].packets
    assert packet['kind'] == 'tx_staged'
    assert packet['pc'] == pc
    assert packet['decoded']['ns'] == 64
    assert packet['tx_payload_ring'] == {'read': 0x84f8, 'write': 0x650b,
                                        'queued_bytes': 19, 'compression_flush_enabled': True}
    assert uc.retired == 4
    uc.mem_write(base + 0xca92, b'\x00\x00')
    traces[0].on_code(uc, layout['rx_pc'], 6, None)
    assert traces[0].packets[-1]['tx_payload_ring']['queued_bytes'] is None


def test_bad_signature_fails_before_installing_hooks():
    m = machine()
    m.uc.mem_write(0x907b3, b'\x00')
    with pytest.raises(ValueError, match='signature'):
        RomLapmTrace(m)
    assert not m.uc.hooks


def test_offline_and_invalid_ring_are_not_presented_as_verified_frames():
    m = machine()
    trace = RomLapmTrace(m)
    m.online_mode = False
    trace.on_code(m.uc, 0x907b3, 6, None)
    assert not trace.packets
    m.online_mode = True
    trace.on_code(m.uc, 0x907b3, 6, None)
    assert trace.packets[0]['invalid_ring_bounds']
    assert 'decoded' not in trace.packets[0]
