from tools.analyze_lapm_trace import analyze


def packet(frame, nr, *, kind='rx_crc_gate', valid=True, i_frame=False):
    return dict(line_frame=frame, cpu_instructions=frame * 100, kind=kind,
                firmware_crc_valid=valid, ring_crc_matches_firmware=valid,
                decoded=dict(type='I' if i_frame else 'RR', nr=nr, ns=1, pf=1),
                flow_flags=0, rx_read=0, rx_write=0, state_hex='', timer_reload=30,
                header_hex='')


def trace(packets):
    return dict(signature_verified=True, origin_line_frame=0, line_frame_samples=160,
                packets=packets, states=[], counts={})


def test_ack_observations_handle_wrap_without_using_rejected_or_staged_headers():
    packets = [packet(1, 126), packet(2, 127), packet(3, 0),
               packet(4, 10, valid=False), packet(5, 75, kind='tx_staged'),
               packet(6, 1, i_frame=True), packet(7, 2), packet(8, 2), packet(9, 1)]
    result = analyze(trace(packets))
    rx = [p for p in result['control_frames'] if p['direction'] == 'rx']
    assert [p['previous_rx_nr'] for p in rx] == [None, 126, 127, 1, 2, 2]
    assert [p['rx_nr_delta_mod128'] for p in rx] == [None, 1, 1, 1, 0, 127]
    staged, = [p for p in result['control_frames'] if p['direction'] == 'tx_staged']
    assert 'previous_rx_nr' not in staged
    assert result['excluded_rx'] == {'firmware_crc_rejected': 1}


def test_filtered_window_does_not_invent_prior_ack_context():
    result = analyze(trace([packet(1, 3), packet(2, 4), packet(3, 5)]),
                     start_line_frame=2, end_line_frame=3)
    event, = result['control_frames']
    assert event['nr'] == 4
    assert event['previous_rx_nr'] is None
    assert event['rx_nr_delta_mod128'] is None
