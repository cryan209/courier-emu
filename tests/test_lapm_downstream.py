import pytest

from tools import correlate_lapm_downstream as tool


@pytest.fixture
def pair(monkeypatch):
    tag = 2900
    event = dict(crc_valid=True, decoded=dict(type='I', ns=89), frame_sha256='original',
                 first_group_instruction=90, last_group_instruction=120,
                 closing_flag_first_group_instruction=117)
    monkeypatch.setattr(tool, 'decode_analog', lambda _trace: [dict(
        capture_runs=1, unverified_snapshots=0, unsupported_rows=0,
        decoded_runs=[dict(events=[event, dict(event, crc_valid=False)])])])
    monkeypatch.setattr(tool, 'compare_window', lambda _result: dict(
        rate_request_line_frame=tag, line_frame_samples=160,
        endpoints={'analog': {'longest_completed_i_gaps_at_least_half_second': {'rx': None}}}))
    candidate = dict(kind='rx_crc_gate', decoded=dict(type='I', ns=89), line_frame=tag + 10,
                     firmware_crc_valid=True, ring_crc_matches_firmware=True, frame_sha256='original')
    trace = dict(packets=[dict(candidate, frame_sha256='retry'),
                          dict(candidate, ring_crc_matches_firmware=False),
                          dict(candidate, line_frame=tag + 325)])
    status = dict(pc='8487', armed=True, done=True, rows=19, gaps=0, origin_frame=1945, transitions=[])
    result = dict(analog={'rom_link_errors': {
        'rate_trace': {'events': [dict(capture_complete=True, snapshots=[{'dsp': {'instructions': 100}}])]},
        'lapm_trace': trace}, 'dsp_bridge': {'dsp_writes': [
            dict(address=0x6f, instruction=80, value=0xecf, pc=0x8c9c),
            dict(address=0x6f, instruction=115, value=0x8e7, pc=0xf7e1),
            dict(address=0x6f, instruction=121, value=0xecf, pc=0x8c9c),
        ]}}, imodem={'downstream_source_trace': status}, traffic_verified=False)
    poll = dict(candidate, decoded=dict(type='RR', address=3, pf=1, nr=89), cpu_retired=100)
    result['imodem']['lapm_trace'] = dict(
        counts={'state_change': 3},
        packets=[poll, dict(poll, kind='tx_staged', cpu_retired=150)],
        states=[dict(offset=0xe57f, old=11, value=30, cpu_retired=120,
                     line_frame=tag + 10, pc_observed=0xae82b),
                dict(offset=0xe5aa, old=88, value=89, cpu_retired=121,
                     line_frame=tag + 10, pc_observed=0xaf0ce),
                dict(offset=0xe5a5, old=3, value=4, cpu_retired=210,
                     line_frame=tag + 155, pc_observed=0xae799)])
    source_event = dict(crc_valid=True, decoded=dict(type='I', ns=89), frame_sha256='original',
                        first_observed_line_frame=tag-2, last_observed_line_frame=tag-1,
                        first_instruction=9000, last_instruction=10000)
    source = dict(direction='downstream', capture=dict(status, reason='frame-limit'),
                  events=[source_event, dict(source_event, first_instruction=9001),
                          dict(source_event, frame_sha256='not-the-same-frame'),
                          dict(source_event, first_observed_line_frame=tag + 30,
                               last_observed_line_frame=tag + 30)])
    return result, source, candidate


def test_crosses_gate_close_and_never_confuses_retry_header_for_exact_frame(pair):
    result, source, _ = pair
    report = tool.correlate(result, native_source=source)
    row, = report['analog_pre_gate_i_frames']
    assert report['traffic_verified'] is False
    assert row['analog_cpu_hash_matches'] == []
    assert len(row['native_source_hash_matches']) == 2  # Do not choose one duplicate.
    assert row['analog_gate_writes']['prior_retained_write']['receive_enabled'] is True
    closing, = row['analog_gate_writes']['retained_writes_during_frame']
    assert closing['receive_enabled'] is False
    assert closing['relative_to_request_dsp_instruction'] == 15
    assert row['analog_closing_flag_gate_writes'] == {
        'prior_retained_write': closing, 'retained_writes_during_frame': [],
    }
    recovery = report['imodem_recovery_landmarks']
    assert recovery['first_peer_rr_poll_nr'] == 89
    assert [(w['offset'], w['old'], w['new'])
            for w in recovery['ack_and_retry_timer_writes_between_observations']] == [
                (0xe57f, 11, 30), (0xe5aa, 88, 89)]
    assert recovery['local_recovery_entry']['relative_line_frame'] == 155


def test_counts_only_verified_cpu_hash_and_labels_absent_source(pair):
    result, _, candidate = pair
    result['analog']['rom_link_errors']['lapm_trace']['packets'].append(candidate)
    row, = tool.correlate(result)['analog_pre_gate_i_frames']
    assert row['native_source_hash_matches'] is None
    assert row['analog_cpu_hash_matches'] == [{
        'decoded': {'type': 'I', 'ns': 89}, 'frame_sha256': 'original', 'relative_line_frame': 10,
    }]


def test_truncated_state_trace_cannot_claim_absence_of_ack_or_timer_writes(pair):
    result, _, _ = pair
    result['imodem']['lapm_trace']['counts']['state_change'] += 1
    recovery = tool.correlate(result)['imodem_recovery_landmarks']
    assert recovery['ack_and_retry_timer_writes_between_observations'] is None
    assert recovery['local_recovery_entry'] is None


def test_rejects_unrelated_source_capture(pair):
    result, source, _ = pair
    source['capture']['origin_frame'] += 1
    with pytest.raises(ValueError, match='does not match the pair result'):
        tool.correlate(result, native_source=source)


def test_rejects_incomplete_analog_capture(pair):
    result, _, _ = pair
    result['analog']['rom_link_errors']['rate_trace']['events'][0]['capture_complete'] = False
    with pytest.raises(ValueError, match='incomplete analog rate bit capture'):
        tool.correlate(result)
