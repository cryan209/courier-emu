import io
import json
from pathlib import Path

import pytest

from courier_emu.v120 import crc16
from tools.analyze_upstream_gate import analyze, cpu_ack_witnesses
from tools.imodem_upstream_gate import (BUFFER_FIELDS, BUFFER_READER_SIGNATURE, DESCRAMBLER_PC,
                                        DESCRAMBLER_SIGNATURE, TX_FIELDS, TX_PC, TX_SIGNATURE,
                                        UpstreamGateTrace)
from test_imodem_upstream_gate import Core


def capture():
    data = bytes.fromhex('01016c')
    data += (crc16(data) ^ 0xffff).to_bytes(2, 'little')
    flag = [0, 1, 1, 1, 1, 1, 1, 0]
    bits, ones = list(flag), 0
    for byte in data:
        for b in range(8):
            bit = (byte >> b) & 1
            bits.append(bit)
            ones = ones + 1 if bit else 0
            if ones == 5:
                bits.append(0)
                ones = 0
    bits += flag
    sink, core = io.StringIO(), Core()
    trace = UpstreamGateTrace(sink)
    trace.sample(core, 100)
    core.rows = [[1000 + i, 2000 + i, 0, 6, 0, 0,
                  sum(v << b for b, v in enumerate(bits[i:i+8])), len(bits[i:i+8])]
                 for i in range(0, len(bits), 8)]
    trace.sample(core, 101)
    trace.finish()
    return [json.loads(line) for line in sink.getvalue().splitlines()]


def test_independently_crc_qualifies_ack_with_closed_gate():
    result = analyze(capture())
    event, = result['events']
    assert event['crc_valid']
    assert event['decoded'] == dict(address=1, control=1, type='RR', nr=54, pf=0)
    assert event['closed_gate_groups'] > 0
    assert event['first_observed_line_frame'] == event['last_observed_line_frame'] == 101


@pytest.mark.parametrize('kind,firmware,independent,verdict', [
    ('rx_crc_gate', True, True, 'unique'),
    ('tx_staged', True, True, 'missing'),
    ('rx_crc_gate', False, True, 'missing'),
    ('rx_crc_gate', True, False, 'missing'),
])
def test_cpu_ack_requires_real_receive_and_two_crc_checks(kind, firmware, independent, verdict):
    result = analyze(capture())
    event, = result['events']
    packet = dict(kind=kind, firmware_crc_valid=firmware,
                  ring_crc_matches_firmware=independent, line_frame=101,
                  header_hex=event['header_hex'])
    trace = dict(signature_verified=True, profile='imodem', line_frame_samples=160,
                 packets=[packet])
    assert cpu_ack_witnesses(result, trace)[0]['verdict'] == verdict
    if verdict == 'unique':
        trace['packets'].append(dict(packet))
        assert cpu_ack_witnesses(result, trace)[0]['verdict'] == 'ambiguous'


def test_downstream_source_is_not_mislabeled_as_an_upstream_ack_witness():
    records = capture()
    records[0].update(pc=f'{TX_PC:04x}', fields=list(TX_FIELDS),
                      signature=[f'{v:04x}' for v in TX_SIGNATURE])
    records[-1]['pc'] = f'{TX_PC:04x}'
    for record in records[1:-1]:
        record['row'][3] = 7
    result = analyze(records)
    assert result['direction'] == 'downstream'
    assert result['events'][0]['crc_valid']
    with pytest.raises(ValueError):
        cpu_ack_witnesses(result, dict(signature_verified=True, profile='imodem',
                                      line_frame_samples=160, packets=[]))


def test_descrambler_decodes_accumulator_and_retains_raw_input_separately():
    rows = capture()
    rows[0].update(pc=f'{DESCRAMBLER_PC:04x}', signature=[f'{v:04x}' for v in DESCRAMBLER_SIGNATURE])
    rows[-1]['pc'] = rows[0]['pc']
    for record in rows[1:-1]:
        row = record['row']
        row[2], row[6] = row[6], 0
    result = analyze(rows, include_raw_runs=True)
    assert result['events'][0]['crc_valid']
    assert result['events'][0]['decoded']['nr'] == 54
    raw, = result['raw_runs']
    assert len(raw) == sum(record['row'][7] for record in rows[1:-1])
    assert not any(raw)


def test_extended_ring_capture_requires_reader_signature_but_decodes_same_hdlc_groups():
    rows = capture()
    rows[0].update(pc=f'{DESCRAMBLER_PC:04x}', signature=[f'{v:04x}' for v in DESCRAMBLER_SIGNATURE],
                   fields=list(BUFFER_FIELDS))
    rows[-1]['pc'] = rows[0]['pc']
    for record in rows[1:-1]:
        row = record['row']
        row[2] = row[6]
        row.extend([0] * (len(BUFFER_FIELDS) - len(row)))
    with pytest.raises(ValueError, match='bit-ring reader signature'):
        analyze(rows)
    rows[0]['ring_reader_signature'] = [f'{v:04x}' for v in BUFFER_READER_SIGNATURE]
    assert analyze(rows)['events'][0]['crc_valid']


def test_cpu_ack_trace_signature_and_units_required():
    with pytest.raises(ValueError):
        cpu_ack_witnesses(analyze(capture()), {})


def test_gap_never_splices_ack():
    records = capture()
    records.insert(4, dict(type='gap', frame=101))
    records[-1]['gaps'] = 1
    assert not any(e['crc_valid'] for e in analyze(records)['events'])


def test_saved_failed_call_has_no_missing_upstream_ack_publications():
    root = Path('artifacts/imodem-compression-upstream-gate-90-third')
    capture_path = root / 'imodem-upstream-gate.jsonl'
    if not capture_path.exists() or not (root / 'result.json').exists():
        pytest.skip('optional saved failed-call capture')
    with capture_path.open() as source:
        analysis = analyze(json.loads(line) for line in source)
    result = json.loads((root / 'result.json').read_text())
    witnesses = cpu_ack_witnesses(analysis, result['imodem']['lapm_trace'])
    assert analysis['capture']['gaps'] == 0
    assert len(witnesses) == 1115
    assert all(w['verdict'] == 'unique' for w in witnesses)
    assert not any(e['crc_valid'] and e['closed_gate_groups'] for e in analysis['events'])
    # ACK publication does not convert the failed whole-call traffic verdict.
    assert result['traffic_verified'] is False
    assert result['traffic_failure'] == 'analog: traffic stalled'


@pytest.mark.parametrize('change', ['signature', 'footer', 'count', 'dp', 'clock', 'totals'])
def test_bad_provenance_or_rows_rejected(change):
    records = capture()
    if change == 'signature':
        records[0]['signature'][0] = '0000'
    elif change == 'footer':
        records.pop()
    elif change == 'count':
        records[1]['row'][7] = 0
    elif change == 'dp':
        records[1]['row'][3] = 5
    elif change == 'clock':
        records[2]['row'][0] = records[1]['row'][0]
    else:
        records[-1]['rows'] += 1
    with pytest.raises(ValueError):
        analyze(records)
