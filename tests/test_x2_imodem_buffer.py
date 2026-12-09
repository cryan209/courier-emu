import pytest

from courier_emu.v120 import crc16
from tools.audit_x2_imodem_buffer import inspect_buffer, replay_unread
from tools.imodem_upstream_gate import BUFFER_FIELDS


def fixture_capture():
    # Last eight bits begin at 121 and straddle the ring boundary. The four
    # next bits were demapped but never fetched by the octet reader.
    bits = [1, 0, 0, 1, 1, 0, 0, 1, 0, 0, 1, 1]
    words = [0]*8
    for n, bit in enumerate(bits, 121):
        words[(n & 127)//16] |= bit << (n & 15)
    before = [100, 200, 0, 6, 0, 8, 0x99, 8, 5, 1, 0xba16, *words]
    after = [120, 222, 0, 6, 0, 8, 1, 2, 5, 1, 0xb8b6, *words]
    rows = [dict(type='header', fields=list(BUFFER_FIELDS)),
            dict(type='bits', frame=4, row=before), dict(type='bits', frame=4, row=after)]
    phase = [dict(old='ba16', new='b8b6', group_instruction_bracket=[100, 120], instruction=110)]
    comparison = dict(first_two_bit_group=dict(imodem_instruction=120, regular_prefix_matches=True,
                                               analog_continuation='001100001111'))
    return rows, phase, comparison


def test_ring_wrap_recovers_undrained_bits_and_validates_their_source():
    rows, phase, comparison = fixture_capture()
    report = inspect_buffer(rows, phase, comparison)
    assert report['last_regular_octet'] == '99'
    assert report['unread_bits_before_switch'] == '0011'
    assert report['unread_ring_bits_still_present']
    assert report['unread_matches_analog_continuation']
    assert report['training_group_bits'] == '10'
    comparison['first_two_bit_group']['regular_prefix_matches'] = False
    assert inspect_buffer(rows, phase, comparison)['unread_matches_analog_continuation'] is None


def test_drain_control_requires_actual_closing_flag_and_fcs():
    flag = [0, 1, 1, 1, 1, 1, 1, 0]
    data = bytes.fromhex('010180')
    data += (crc16(data) ^ 0xffff).to_bytes(2, 'little')
    plain, ones = flag.copy(), 0
    for byte in data:
        for shift in range(8):
            bit = (byte >> shift) & 1
            plain.append(bit)
            ones = ones + 1 if bit else 0
            if ones == 5:
                plain.append(0)
                ones = 0
    plain.extend(flag)
    raw = []
    for i, bit in enumerate(plain):
        raw.append(bit ^ (raw[i-5] if i >= 5 else 0) ^ (raw[i-23] if i >= 23 else 0))
    def word(bits):
        return sum(bit << i for i, bit in enumerate(bits))
    end = len(raw) - 3
    rows = [[0, 0, word(plain[i:min(i+8,end)]), 6, 0, 8, word(raw[i:min(i+8,end)]), min(8, end-i)]
            for i in range(0, end, 8)]
    tail = ''.join(map(str, raw[end:]))
    assert replay_unread(rows, tail[:-1])['newly_completed_crc_frames'] == []
    assert replay_unread(rows, tail)['newly_completed_crc_frames'] == [data.hex()]


def test_ring_audit_cannot_claim_unread_tail_when_consumed_octet_disagrees():
    rows, phase, comparison = fixture_capture()
    rows[1]['row'][6] ^= 1
    with pytest.raises(ValueError, match='C09D'):
        inspect_buffer(rows, phase, comparison)
