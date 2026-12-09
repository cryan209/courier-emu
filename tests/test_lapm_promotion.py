import json
from pathlib import Path

import pytest

from tools.compare_lapm_promotion import compare_window


def packet(frame, kind, *, ns=None, nr=96, pf=0, valid=True, independent=True):
    decoded = dict(type='I' if ns is not None else 'RR', address=3, nr=nr, pf=pf)
    if ns is not None:
        decoded['ns'] = ns
    return dict(kind=kind, line_frame=frame, cpu_instructions=frame * 100,
                firmware_crc_valid=valid, ring_crc_matches_firmware=independent,
                decoded=decoded, header_hex='', flow_flags=0, rx_read=0,
                rx_write=0, state_hex='', timer_reload=30)


def saved_shape():
    packets = [packet(90, 'tx_staged', ns=100),
               packet(95, 'rx_crc_gate', pf=1),
               packet(101, 'rx_crc_gate', pf=1, valid=False),
               packet(102, 'rx_crc_gate', independent=False),
               packet(120, 'rx_crc_gate', ns=12),
               packet(121, 'rx_crc_gate', ns=13, nr=97),
               packet(130, 'tx_staged', ns=96),
               packet(130, 'rx_crc_gate'),  # Same observation counters as restart.
               packet(190, 'rx_crc_gate')]
    trace = dict(signature_verified=True, origin_line_frame=50, window_line_frames=200,
                 line_frame_samples=160, packets=packets, states=[],
                 counts={'tx_staged': 2, 'rx_crc_gate': 7})
    rate = dict(signature_verified=True, counts={'rate_request': 1},
                events=[dict(tag=0x54, line_frame=100)])
    return dict(analog={'rom_link_errors': {'rate_trace': rate, 'lapm_trace': trace}},
                imodem={'lapm_trace': trace}, traffic_verified=False)


def test_aligns_gaps_to_request_and_excludes_unverified_or_unordered_acks():
    result = saved_shape()
    ring = {'read': 0x6500, 'write': 0x6500, 'queued_bytes': 0, 'compression_flush_enabled': True}
    packets = result['imodem']['lapm_trace']['packets']
    packets[1]['tx_payload_ring'] = ring
    packets[2]['tx_payload_ring'] = {**ring, 'queued_bytes': None}
    packets[4]['tx_payload_ring'] = {**ring, 'write': 0x650b, 'queued_bytes': 11}
    packets[7]['tx_payload_ring'] = {**ring, 'write': 0x6510, 'queued_bytes': 16}  # Ties the end.
    result['imodem_serial_session'] = [
        {'direction': 'sent_data', 'instructions': cycles, 'text': f'~CEMU:A:{seq:08x}:payload'}
        for seq, cycles in enumerate((8999, 9000, 13000, 13001))
    ]
    report = compare_window(result, before=25, after=90)
    assert report['traffic_verified'] is False
    assert report['diagnostics_verified'] is None
    endpoint = report['endpoints']['imodem']
    gap = endpoint['longest_completed_i_gaps_at_least_half_second']['tx_staged']
    assert gap['seconds'] == .8
    assert gap['before']['relative_line_frame'] == -10
    assert gap['after']['relative_line_frame'] == 30
    assert [(g['type'], g['count'], g['first_relative_line_frame'])
            for g in gap['rx_nr_matching_resuming_ns']] == [('RR', 1, -5), ('I', 1, 20)]
    assert len(endpoint['pf_controls']) == 1
    assert endpoint['pf_controls'][0]['tx_payload_ring'] == ring
    assert gap['host_dte_submissions'] == {
        'last_before': {'cpu_instructions': 8999, 'sequence': 0},
        'strictly_between': 0, 'tied_to_endpoint': 2,
        'first_after': {'cpu_instructions': 13001, 'sequence': 3},
    }
    assert gap['tx_payload_ring_samples'] == {
        'captured': 3, 'missing': 2, 'invalid_pointers': 1, 'distinct_valid_line_frames': 2,
        'empty': 1, 'nonempty': 1, 'max_queued_bytes': 11,
        'first_valid_relative_line_frame': -5, 'last_valid_relative_line_frame': 20,
    }
    assert endpoint['excluded_rx'] == {'firmware_crc_rejected': 1,
                                       'ring_not_independently_verified': 1}


@pytest.mark.parametrize('samples', [40, 80, 160])
def test_default_promotion_window_has_constant_duration(samples):
    result = saved_shape()
    trace = result['imodem']['lapm_trace']
    scale = 160 // samples
    result['analog']['rom_link_errors']['rate_trace']['events'][0]['line_frame'] *= scale
    trace.update(line_frame_samples=samples, origin_line_frame=50 * scale,
                 window_line_frames=400 * scale)
    for row in trace['packets']:
        row['line_frame'] *= scale
    trace['packets'].append(packet(425 * scale, 'rx_crc_gate'))
    trace['counts']['rx_crc_gate'] += 1
    report = compare_window(result)
    assert [frames * samples for frames in report['relative_window']] == [-4000, 52000]
    assert report['endpoints']['imodem']['longest_completed_i_gaps_at_least_half_second']['tx_staged']['seconds'] == .8


def test_accepts_only_accounted_for_packet_cap_past_window():
    result = saved_shape()
    trace = result['imodem']['lapm_trace']
    trace['packet_limit'] = len(trace['packets'])
    trace['counts']['rx_crc_gate'] += 9
    trace['counts']['packets_dropped_at_limit'] = 9
    assert compare_window(result, before=25, after=90)['traffic_verified'] is False
    with pytest.raises(ValueError, match='packet capture was truncated'):
        compare_window(result, before=25, after=91)
    trace['counts']['packets_dropped_at_limit'] -= 1
    with pytest.raises(ValueError, match='packet capture was truncated'):
        compare_window(result, before=25, after=90)


@pytest.mark.parametrize('defect,message', [
    ('request', 'exactly one signature-verified'), ('truncated', 'packet capture was truncated'),
    ('rewind', 'counter rewind'), ('horizon', 'outside the configured'),
    ('early_exit', 'past the last LAPM observation'), ('scale', 'sizes must match'),
])
def test_refuses_incomparable_or_incomplete_capture(defect, message):
    result = saved_shape()
    analog = result['analog']['rom_link_errors']
    trace = result['imodem']['lapm_trace'] = result['imodem']['lapm_trace'].copy()
    after = 90
    if defect == 'request':
        analog['rate_trace']['counts']['rate_request'] = 2
    elif defect == 'truncated':
        trace['packets'] = trace['packets'][1:]
    elif defect == 'rewind':
        trace['packets'] = [trace['packets'][1], *trace['packets'][:1], *trace['packets'][2:]]
    elif defect == 'horizon':
        trace['window_line_frames'] = 100
    elif defect == 'early_exit':
        after = 93
    elif defect == 'scale':
        trace['line_frame_samples'] = 80
    with pytest.raises(ValueError, match=message):
        compare_window(result, before=25, after=after)


@pytest.mark.parametrize('name,pause,piggybacks', [
    ('imodem-compression-upstream-gate-90-third', 5.68, 256),
    ('imodem-rate-trigger-steady90', 5.8, 270),
    ('imodem-full-rate-lapm-only-90-diagnostics', .7, 0),
    ('imodem-full-rate-lapm-only-90', .72, 0),
])
def test_saved_failures_and_controls(name, pause, piggybacks):
    path = Path(__file__).resolve().parents[1] / 'artifacts' / name / 'result.json'
    if not path.is_file():
        pytest.skip('optional saved two-sided capture not present')
    report = compare_window(json.loads(path.read_text()))
    gap = report['endpoints']['imodem']['longest_completed_i_gaps_at_least_half_second']['tx_staged']
    assert gap['seconds'] == pause
    assert gap['tx_payload_ring_samples'] is None
    assert sum(g['count'] for g in gap['rx_nr_matching_resuming_ns'] if g['type'] == 'I') == piggybacks
