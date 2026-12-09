from hashlib import sha256
import json
from pathlib import Path

import pytest

from courier_emu.rom_rate_trace import TX_DEQUEUE_CAPTURE
from courier_emu.v120 import crc16
from tools.analyze_rate_trace import analyze, merge_captures


def encoded_rows(payload=b'rate-boundary-payload'):
    data = bytes.fromhex('01d0c6') + payload
    data += (crc16(data) ^ 0xffff).to_bytes(2, 'little')
    flag = [0, 1, 1, 1, 1, 1, 1, 0]
    bits, ones = list(flag), 0
    for octet in data:
        for b in range(8):
            bit = (octet >> b) & 1
            bits.append(bit)
            ones = ones + 1 if bit else 0
            if ones == 5:
                bits.append(0)
                ones = 0
    bits += flag
    bits += [0] * (-len(bits) % 8)
    rows = [[1000 + i, i * 100, 0, 6, 0,
             sum(bit << b for b, bit in enumerate(bits[i:i + 8])), 8]
            for i in range(0, len(bits), 8)]
    return data, rows


def report(snapshots):
    return dict(signature_verified=True, bit_pc=0x8304, bit_addresses=[0x320, 0x322],
                events=[dict(pc=0x94041, data=12, line_frame=2915, snapshots=snapshots)])


def snapshot(rows, verified=True):
    return dict(signature_verified=verified, rows=rows)


def valid_frames(result):
    return [event for run in result[0]['decoded_runs'] for event in run['events']
            if event['crc_valid']]


def test_overlapping_captures_recover_exact_frame_without_duplicate_bits():
    data, rows = encoded_rows()
    snapshots = [snapshot(rows[:15]), snapshot(rows[10:23]), snapshot(rows[20:])]
    result = analyze(report(snapshots))
    frame, = valid_frames(result)
    assert frame['complete_hex'] == data.hex()
    assert frame['frame_sha256'] == sha256(data).hexdigest()
    assert frame['decoded']['ns'] == 104
    assert result[0]['capture_runs'] == 1
    assert result[0]['decoded_runs'][0]['groups'] == len(rows)


def test_opt_in_rx_raw_bits_keep_same_core_group_positions():
    _, rows = encoded_rows()
    capture = report([snapshot(rows[:14]), snapshot(rows[12:])])
    decoded, = analyze(capture, include_raw_runs=True)[0]['decoded_runs']
    assert decoded['raw_bits'] == [(row[5] >> b) & 1 for row in rows for b in range(row[6])]
    assert decoded['raw_groups'] == [(i * 8, row[0]) for i, row in enumerate(rows)]
    assert 'raw_bits' not in analyze(capture)[0]['decoded_runs'][0]


def test_rx_preroll_recovers_a_frame_straddling_the_request():
    data, rows = encoded_rows()
    capture = report([snapshot(rows[10:])])
    assert valid_frames(analyze(capture)) == []
    capture['events'][0]['pre_request_bit_snapshots'] = [snapshot(rows[:12])]
    frame, = valid_frames(analyze(capture))
    assert frame['frame_sha256'] == sha256(data).hexdigest()
    assert frame['closing_flag_first_group_instruction'] == rows[(frame['end_bit'] - 8) // 8][0]
    assert frame['last_group_instruction'] == rows[(frame['end_bit'] - 1) // 8][0]


def test_missing_interval_is_never_spliced_into_a_crc_qualified_frame():
    _, rows = encoded_rows()
    result = analyze(report([snapshot(rows[:12]), snapshot(rows[13:])]))
    assert result[0]['capture_runs'] == 2
    assert valid_frames(result) == []


def test_tx_trace_uses_formatter_dp_and_address_pair():
    data, rows = encoded_rows()
    for row in rows:
        row[3] = 7
    tx = report([snapshot(rows)]) | {'bit_source': 'tx', 'bit_pc': 0x82b9, 'bit_addresses': [0x3d0, 0x3d2]}
    result = analyze(tx)
    frame, = valid_frames(result)
    assert frame['frame_sha256'] == sha256(data).hexdigest()
    assert result[0]['bit_source'] == 'tx'
    with pytest.raises(ValueError, match='unsupported rate trace'):
        analyze(tx | {'bit_addresses': [0x320, 0x322]})
    rows[12][3] = 6
    assert valid_frames(analyze(tx)) == []


def test_tx_queue_descrambler_requires_distinct_crc_witnesses():
    a, left = encoded_rows()
    b, right = encoded_rows(b'another distinct frame')

    def queue(rows):
        scrambled = [0] * 24
        for row in rows:
            for i in range(row[6]):
                scrambled.append(((row[5] >> i) & 1) ^ scrambled[-5] ^ scrambled[-23])
        packed = [[1000 + i, i * 100, 0, 7, 0,
                   sum(bit << k for k, bit in enumerate(scrambled[i:i + 8])), 8]
                  for i in range(0, len(scrambled), 8)]
        return report([snapshot(packed)]) | {'bit_source': 'tx_queue', 'bit_pc': 0xb360,
                                             'bit_addresses': [0x3d0, 0x3d2]}

    with pytest.raises(ValueError, match='two distinct CRC-valid frames'):
        analyze(queue(left + left))
    result = analyze(queue(left + right), include_raw_runs=True)
    assert result[0]['descrambler_tap'] == 5
    assert [frame['complete_hex'] for frame in valid_frames(result)] == [a.hex(), b.hex()]
    run, = result[0]['decoded_runs']
    assert run['raw_bits'][:24] == [0] * 24
    assert valid_frames(result)[0]['first_group_instruction'] == 1024


def test_dequeue_decodes_unaligned_reads_and_splits_cursor_discontinuities():
    a, left = encoded_rows()
    b, right = encoded_rows(b'last frame across ring wrap')
    scrambled = [0] * 24
    for row in left + right:
        for i in range(row[6]):
            scrambled.append(((row[5] >> i) & 1) ^ scrambled[-5] ^ scrambled[-23])
    rows = []
    initial = 123
    for i in range(0, len(scrambled), 8):
        cursor = (initial + i) & 127
        index, shift = divmod(cursor, 16)
        low_index = i - shift
        window = [scrambled[j] if 0 <= j < len(scrambled) else 0 for j in range(low_index, low_index + 32)]
        ring = [0] * 8
        for word in range(2):
            ring[(index + word) & 7] = sum(v << k for k, v in enumerate(window[16 * word:16 * (word + 1)]))
        high = ring[(index + 1) & 7] << 16
        rows.append([i + 1000, i * 100, high, 7, 0, (cursor + 8) & 127, 8, 0x22a + index, *ring])
    pc, _, _, addresses, _ = TX_DEQUEUE_CAPTURE
    trace = report([snapshot(rows)]) | {'bit_source': 'tx_dequeue', 'bit_pc': pc, 'bit_addresses': list(addresses)}
    result = analyze(trace, include_raw_runs=True)
    assert result[0]['cursor_breaks'] == 0
    (run,) = result[0]['decoded_runs']
    assert run['raw_bits'] == scrambled
    assert [f['complete_hex'] for f in valid_frames(result)] == [a.hex(), b.hex()]
    rows[10][7] ^= 1
    with pytest.raises(ValueError, match='disagree with DSP state'):
        analyze(trace)
    rows[10][7] ^= 1
    # A late discontinuity must not splice data across the missing group.
    trace['events'][0]['snapshots'][0]['rows'] = rows + [[rows[-1][0] + 8, *rows[0][1:]]]
    result = analyze(trace)
    assert result[0]['cursor_breaks'] == 1
    assert len(result[0]['decoded_runs']) == 2


def test_unsupported_row_splits_the_bitstream():
    _, rows = encoded_rows()
    rows[12][6] = 0
    result = analyze(report([snapshot(rows)]))
    assert result[0]['unsupported_rows'] == 1
    assert valid_frames(result) == []


def test_unverified_snapshot_breaks_continuity_even_when_later_rows_overlap():
    _, rows = encoded_rows()
    result = analyze(report([snapshot(rows[:15]), snapshot([], False), snapshot(rows[10:])]))
    assert result[0]['unverified_snapshots'] == 1
    assert result[0]['capture_runs'] == 2
    assert valid_frames(result) == []


def test_disagreeing_overlap_is_rejected():
    _, rows = encoded_rows()
    changed = [list(row) for row in rows[10:]]
    changed[0][5] ^= 1
    with pytest.raises(ValueError, match='overlapping capture rows disagree'):
        merge_captures([snapshot(rows[:15]), snapshot(changed)])


def test_unknown_trace_is_rejected():
    with pytest.raises(ValueError, match='unsupported rate trace'):
        analyze(report([]) | {'signature_verified': False})


@pytest.mark.parametrize('directory, expected', [
    ('imodem-rate-boundary-receiver-capture', [53, 54, 55]),
    ('imodem-rate-boundary-receiver-restored', [11, 12, 13, 14]),
])
def test_saved_receiver_capture_contains_valid_frames_missing_at_cpu_gate(directory, expected):
    path = Path('artifacts') / directory / 'result.json'
    if not path.exists():
        pytest.skip('optional retained local pair recording')
    saved = json.loads(path.read_text())['analog']['rom_link_errors']
    result = analyze(saved['rate_trace'])
    frames = [frame for frame in valid_frames(result) if frame['decoded']['type'] == 'I']
    assert [frame['decoded']['ns'] for frame in frames] == expected
    received = {p.get('frame_sha256') for p in saved['lapm_trace']['packets']
                if p['kind'] == 'rx_crc_gate' and p.get('firmware_crc_valid')
                and p.get('ring_crc_matches_firmware')}
    assert all(frame['frame_sha256'] not in received for frame in frames)
