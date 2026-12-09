from array import array
import random

import pytest

from courier_emu.rom_rate_trace import TX_SYMBOL_CAPTURE
from courier_emu.v120 import crc16
from tools.audit_x2_upstream_symbols import inspect_pcm, inspect_ring, inspect_symbols, shared_pcm


def test_symbol_capture_preserves_continuation_and_cursor_at_cutover():
    pc, _, _, addresses, dp = TX_SYMBOL_CAPTURE
    def row(i, phase):
        return [i, i * 10, 0, dp, 0, 0xffff, 3, 124, 11, phase, 0x8e7]
    snap = dict(signature_verified=True, rows=[row(2, 0xb006), row(3, 0xaeab)], dsp={'cycles': 25})
    trace = dict(signature_verified=True, bit_source='tx_symbol', bit_pc=pc, bit_addresses=list(addresses),
                 events=[dict(line_frame=2955, capture_complete=True, snapshots=[snap],
                              pre_request_bit_snapshots=[dict(signature_verified=True,
                                                             rows=[row(1, 0xafc9), row(2, 0xb006)])])])
    report = inspect_symbols(trace)
    assert report['symbols_after_request_snapshot'] == 1
    assert report['median_pre_request_cycles_per_symbol'] == 10
    assert report['terminal_points'][-1] == {
        'relative_cycles': 5, 'iq': [-1, 3], 'read_cursor': 124, 'write_cursor': 11, 'mapping_phase': 0xaeab,
    }
    snap['rows'][-1][7] = 128
    with pytest.raises(ValueError, match='unsupported symbol row'):
        inspect_symbols(trace)


def test_ring_switch_preserves_crc_frame_that_crosses_the_unread_boundary():
    flag = [0, 1, 1, 1, 1, 1, 1, 0]
    plain = [0] * 24 + flag
    for nr in (2, 4, 6):
        data = bytes([1, 1, nr])
        data += (crc16(data) ^ 0xffff).to_bytes(2, 'little')
        ones = 0
        for word in data:
            for i in range(8):
                bit = (word >> i) & 1
                plain.append(bit)
                ones = ones + 1 if bit else 0
                if ones == 5:
                    plain.append(0)
                    ones = 0
        plain.extend(flag)
    scrambled = []
    for i, bit in enumerate(plain):
        scrambled.append(bit ^ (scrambled[i - 5] if i >= 5 else 0)
                         ^ (scrambled[i - 23] if i >= 23 else 0))
    def row(read, write, phase):
        ring = [0] * 8
        for i in range(max(0, write - 128), write):
            ring[i % 128 // 16] |= scrambled[i] << (i % 16)
        return [read, read * 10, 0, 7, 0, 1, 1, read % 128, write % 128, phase, 0, *ring]
    split = len(scrambled) - 16
    rows = [row(i, min(i + 32, len(scrambled)), 0xafc9) for i in range(0, split, 8)]
    rows.append(row(split, len(scrambled), 0xb006))
    rows.append(row(split, len(scrambled), 0xaeab))
    report = inspect_ring([rows], 0)
    assert report['unread_bits'] == 16
    out, = report['complete_unread_or_crossing_frames']
    assert out['crc_valid'] and out['complete_hex'].startswith('010106')
    rows[-1][-1] ^= 1
    with pytest.raises(ValueError, match='ring changed'):
        inspect_ring([rows], 0)


def test_shared_pcm_extends_a_unique_anchor_in_both_directions():
    rng = random.Random(923)
    left, right = (array('h', (rng.randrange(-2000, 2000) for _ in range(2000))) for _ in range(2))
    right[572:1372] = left[500:1300]
    assert shared_pcm(left, right, 250, 250) == dict(samples=800, sample_rate=8000,
                                                     left_relative_sample_span=[250, 1050],
                                                     right_relative_sample_span=[322, 1122])
    with pytest.raises(ValueError, match='no unique'):
        shared_pcm(left, right, 250, 650)


def test_pcm_energy_is_bounded_and_does_not_assume_silence():
    rows = inspect_pcm([int(i % 2) * 100 for i in range(4000)], 480)
    assert next(row for row in rows if row['relative_sample'] == 0) == {
        'relative_sample': 0, 'rms': 70.71, 'peak': 100, 'distinct_values': 2,
    }
    with pytest.raises(ValueError, match='truncated PCM'):
        inspect_pcm([1] * 100, 0)
