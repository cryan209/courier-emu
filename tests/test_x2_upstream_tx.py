import pytest

from tools import audit_x2_upstream_tx as tool


@pytest.fixture
def case(monkeypatch):
    monkeypatch.setattr(tool, 'compare_window', lambda _: dict(
        rate_request_line_frame=2918, traffic_verified=False, diagnostics_verified=True,
        endpoints={'analog': {'longest_completed_i_gaps_at_least_half_second': {
            'rx': {'after': {'ns': 89}}}}}))
    monkeypatch.setattr(tool, '_upstream_ack', lambda *args: dict(
        expected_rr_p0_with_fcs_hex='0101b25113', valid_exact_native_rr_p0_ranges=[]))
    row = dict(first_group_instruction=100, last_group_instruction=200, frame_sha256='qux')
    monkeypatch.setattr(tool, 'decode_analog', lambda rate: [dict(
        capture_runs=1, unverified_snapshots=0, unsupported_rows=0, decoded_runs=[dict(
            first_instruction=50, last_instruction=400, events=[
                dict(row, kind='frame', crc_valid=True, complete_hex='0101b25113'),
                dict(row, kind='abort', crc_valid=False, complete_hex='0101b25103'),
                dict(row, kind='frame', crc_valid=True, complete_hex='0101b05113'),
            ])])])
    rate = dict(bit_source='tx', events=[dict(capture_complete=True,
                                             snapshots=[{'dsp': {'instructions': 150}}])])
    result = dict(analog={'rom_link_errors': {'rate_trace': rate}})
    return rate, result


def test_only_exact_valid_rr_and_malformed_prefix_are_selected(case):
    _, result = case
    report = tool.audit(result, {})
    assert report['traffic_verified'] is False
    assert report['analog_tx_formatter']['crc_valid_frames_all_types'] == 2
    complete, abort = report['analog_tx_formatter']['expected_rr_observations']
    assert complete['crc_valid'] and complete['first_relative_instruction'] == -50
    assert abort['kind'] == 'abort' and not abort['crc_valid']
    assert report['imodem_pre_gate']['valid_exact_native_rr_p0_ranges'] == []


def test_other_staged_rr_can_be_corrupted_even_when_gap_resumes_at_different_nr(case, monkeypatch):
    _, result = case
    staged = [0]

    def ack(_result, _capture, _frame, nr):
        if nr == 88:
            return dict(expected_rr_p0_with_fcs_hex='0101b05113', analog_staged_relative_frames=staged,
                        malformed_prefix_observations=[{'observed_prefix_hex': '0101b05100'}])
        return dict(expected_rr_p0_with_fcs_hex='0101b25113')

    monkeypatch.setattr(tool, '_upstream_ack', ack)
    native = dict(events=[dict(first_observed_line_frame=2922, last_observed_line_frame=2924,
                               crc_valid=False, kind='abort', header_hex='0101b05100', closed_gate_groups=0)])
    report = tool.audit(result, native)
    matches = report['analog_tx_formatter']['other_staged_rr_with_malformed_rx_prefix']
    assert [entry['source']['header_hex'] for entry in matches] == ['0101b05113']
    staged.clear()
    assert not tool.audit(result, native)['analog_tx_formatter']['other_staged_rr_with_malformed_rx_prefix']


def test_raw_continuation_keeps_fixed_offset_and_reports_short_observation():
    assert tool.raw_continuation([0, 1, 0, 1, 1], [1, 1, 1, 1], 1, 2, 5) == {
        'compared_bits': 2, 'first_mismatch_from_anchor': 1, 'mismatches': 1,
    }


def test_mismatch_maps_to_the_group_that_contains_the_bit():
    report = tool.raw_mismatch_location({'first_mismatch_from_anchor': 5},
                                       {'raw_group_ranges': [[(0, 104, True, 1234, 8), (8, 105, False, 9999, 2)]]},
                                       {'run': 0, 'start_bit': 3}, 100)
    assert report == {'first_mismatch_imodem_observed_relative_frame': 5,
                      'first_mismatch_imodem_gate_open': False, 'first_mismatch_imodem_instruction': 9999,
                      'first_mismatch_imodem_group_width': 2, 'previous_imodem_group_width': 8}


def test_rx_capture_cannot_be_used_as_a_tx_capture(case):
    rate, result = case
    rate['bit_source'] = 'rx'
    with pytest.raises(ValueError, match='expected a 403 TX'):
        tool.audit(result, {})
