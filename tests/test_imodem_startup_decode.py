from pathlib import Path

import pytest

from courier_emu.v120 import crc16
from tools.audit_x2_downstream_transition import common_suffix, pattern_hits, receiver_witness, scan
from tools.decode_imodem_startup import TABLE, inspect
from tools.imodem_receive_boundary import hdlc_events

FLAG = [0, 1, 1, 1, 1, 1, 1, 0]


def encode(frames):
    """Independent fixture encoder: stuffing, scrambling, then six-symbol mapping."""
    bits = FLAG * 8
    for data in frames:
        ones = 0
        for byte in data:
            for shift in range(8):
                bit = byte >> shift & 1
                bits.append(bit)
                ones = ones + 1 if bit else 0
                if ones == 5:
                    bits.append(0)
                    ones = 0
        bits.extend(FLAG * 2)
    bits.extend(FLAG * 8)
    bits = bits[:len(bits) // 24 * 24]
    scrambled = []
    for i, bit in enumerate(bits):
        scrambled.append(bit ^ (scrambled[i - 18] if i >= 18 else 0)
                         ^ (scrambled[i - 23] if i >= 23 else 0))
    result, parity = bytearray(), 0
    for i in range(0, len(scrambled), 24):
        group = scrambled[i:i + 24]
        amplitude = sum(bit << shift for shift, bit in enumerate(group[5:]))
        digits = []
        for _ in range(6):
            amplitude, digit = divmod(amplitude, 9)
            digits.append(digit)
        positions = sorted(sorted(range(6), key=lambda p: (-digits[p], p))[:5])
        signs = [0] * 6
        for bit, position in zip(group[:5], positions):
            signs[position] = bit ^ parity
            parity = signs[position]
        result.extend(TABLE[digit] ^ (sign << 7) for digit, sign in zip(digits, signs))
    return bytes(result)


def frame(number):
    data = bytes((1, number << 1, 0)) + bytes(range(64)) + b'\xff' * 3
    return data + (crc16(data) ^ 0xffff).to_bytes(2, 'little')


@pytest.mark.parametrize('phase', range(6))
def test_all_alignments_recover_exact_octets_and_group_positions(phase):
    expected = [frame(i) for i in range(4)]
    recording = b'\xff' * phase + encode(expected)
    result = inspect(recording)
    assert result['alignment_phase'] == phase
    assert result['out_of_table_groups'] == 0
    assert result['crc_valid_frames'] == 4
    assert [e['complete_hex'] for e in result['events']] == [x.hex() for x in expected]
    for event in result['events']:
        assert event['crc_valid']
        assert phase <= event['first_group_sample'] < event['end_group_sample'] <= len(recording)


def test_bad_crc_is_retained_not_repaired_or_hidden_by_alignment_search():
    frames = [frame(i) for i in range(4)]
    damaged = bytearray(frames[1])
    damaged[12] ^= 1
    frames[1] = bytes(damaged)
    result = inspect(encode(frames))
    assert result['crc_valid_frames'] == 3
    assert len(result['events']) == 4
    assert not result['events'][1]['crc_valid']
    assert result['events'][1]['complete_hex'] == frames[1].hex()


def test_out_of_table_octet_cannot_be_dropped_to_join_valid_fragments():
    recording = bytearray(encode([frame(i) for i in range(4)]))
    recording[len(recording) // 2] = 0xff
    with pytest.raises(ValueError, match='no startup alignment'):
        inspect(bytes(recording))


@pytest.mark.parametrize('start,end', [(-1, 6), (0, 0), (0, 7), (5, 4)])
def test_reject_invalid_sample_bounds(start, end):
    with pytest.raises(ValueError, match='sample interval'):
        inspect(b'\xff' * 6, start_sample=start, end_sample=end)


@pytest.mark.parametrize('group,reason', [(b'\xff' * 6, 'amplitude_outside_startup_table'),
                                          (bytes([TABLE[-1]] * 6), 'amplitude_word_overflow')])
def test_tail_scan_never_resynchronizes_past_first_impossible_group(group, reason):
    good = b'\xff' * 5 + encode([frame(i) for i in range(3)])
    data = good + group + encode([frame(i) for i in range(3, 6)])
    first, boundary, why, bits = scan(data, 0, len(good)-12, len(data))
    assert (first, boundary, why) == (5, len(good), reason)
    assert [e['complete_hex'] for e in hdlc_events(bits) if e['crc_valid']] == [frame(i).hex() for i in range(3)]
    with pytest.raises(ValueError, match='within scan limit'):
        scan(data, 0, len(good)-12, len(good)+5)


def test_common_suffix_only_uses_fixed_boundary_and_group_phase():
    assert common_suffix([[0, 1, 0, 0], [1, 1, 0, 0], [0, 0, 0]]) == 2
    with pytest.raises(ValueError, match='outside capture'):
        common_suffix([[0, 0], [1, 0, 0]])
    bits = [0] * 60
    for pos in (1, 20, 49):
        bits[pos:pos+3] = [1, 1, 0]
    assert pattern_hits(bits, [1, 1, 0], aligned=True) == [1, 49]


def test_receiver_witness_is_anchored_once_and_does_not_hide_a_mismatch():
    source = [dict(complete_hex=packet, end_bit=end, crc_valid=True)
              for packet, end in [('a', 27), ('b', 42)]]
    local = [dict(e, end_bit=e['end_bit']-10) for e in source]
    bits = [0] * 230
    bits[61:62] = [1]
    observed = bits[10:]
    observed[50] = 1  # One bit before the marker, despite the exact marker itself.
    captured = dict(events=local, raw_bits=observed, raw_groups=[(0, 100), (51, 200), (192, 300)])
    witness = receiver_witness(bits, source, captured, 61, [], 100)
    assert witness['exact_frame_anchors'] == 2
    assert witness['first_bit_mismatch_relative_to_marker'] == -1
    assert witness['marker_first_instruction'] == 200
    captured['events'][1]['end_bit'] += 1
    assert receiver_witness(bits, source, captured, 61, [], 100)['verdict'] == 'no_unique_fixed_bit_offset'


def test_saved_missing_downstream_frames_were_really_on_the_startup_bearer():
    path = Path('artifacts/imodem-failure-followup-hooks-fixed/imodem-tx.g711')
    if not path.exists():
        pytest.skip('optional retained local pair')
    result = inspect(path.read_bytes(), start_sample=32 * 8000, end_sample=266800)
    assert result['alignment_phase'] == 2
    assert result['out_of_table_groups'] == 0
    missing = [e for e in result['events'] if e['decoded'] and
               e['decoded']['type'] == 'I' and e['decoded']['ns'] in (104, 105, 106)]
    assert [e['complete_hex'][:6] for e in missing] == ['01d0c6', '01d2d4', '01d4d8']
    assert all(e['crc_valid'] for e in missing)
