import pytest

from tools.audit_x2_promotion_bearer import _anchor_offset, _compare, _upstream_ack, resume_sequence


def test_ack_target_uses_confirmed_receive_progress_not_first_post_gate_arrival():
    arrival_gap = dict(after=dict(ns=7))
    advance = dict(seconds_between_confirmed_advances=1.18, before=dict(ns=127), after=dict(ns=0),
                   uncertain_in_gap=[])
    order = dict(longest_receive_advance_gap=advance)
    assert resume_sequence(arrival_gap) == (7, 'crc_arrival_gap_end_unverified')
    assert resume_sequence(arrival_gap, order) == (0, 'verified_vr_advance')
    advance['uncertain_in_gap'].append(dict(ns=0))
    assert resume_sequence(arrival_gap, order) == (None, 'no_qualified_receive_advance_gap')


def test_unique_fixed_offset_flags_insertion_instead_of_realigning():
    source = bytes(range(16))
    destination = b'prefix' + source[:12] + b'~' + source[12:]
    offset, anchor = _anchor_offset(source, destination, 1, anchor_size=4)
    assert (offset, anchor) == (6, 8)
    report = _compare(source, destination, 1, offset, 0, len(source))
    assert report['first_mismatch_source_sample'] == 12
    assert report['mismatches'] == 4


def test_pcm_offsets_must_be_aligned_and_anchor_must_be_unique():
    source = bytes(range(32))
    with pytest.raises(ValueError, match='no exact sample-aligned'):
        _anchor_offset(source, b'!' + source, 2, anchor_size=4)
    with pytest.raises(ValueError, match='ambiguous'):
        _anchor_offset(source, source * 2, 2, anchor_size=4)
    with pytest.raises(ValueError, match='constant'):
        _anchor_offset(bytes(32), bytes(64), 2, anchor_size=4)


def test_compare_refuses_clipping_requested_window_and_counts_words_not_bytes():
    with pytest.raises(ValueError, match='outside'):
        _compare(b'abcdef', b'012345', 2, 1, 0, 3)
    result = _compare(b'abcdef', b'abXXef', 2, 0, 0, 3)
    assert result['mismatches'] == 1
    assert result['first_mismatch_source_sample'] == 1


def test_upstream_abort_with_expected_prefix_is_not_counted_as_valid_ack():
    frame = 2918
    status = dict(pc='84d3', armed=True, done=True, rows=90, gaps=0, origin_frame=1945, transitions=[])
    result = dict(imodem={'upstream_gate_trace': status}, analog={'rom_link_errors': {'lapm_trace': {
        'packets': [dict(kind='tx_staged', header_hex='0101b2', line_frame=frame-1)]}}})
    common = dict(first_observed_line_frame=frame+4, last_observed_line_frame=frame+13)
    capture = dict(direction='upstream', capture=dict(status), events=[
        dict(common, kind='abort', crc_valid=False, header_hex='0101b25103000020', closed_gate_groups=13),
        dict(common, crc_valid=False, header_hex='0101b0', kind='frame', closed_gate_groups=0),
        dict(common, crc_valid=True, header_hex='0301b360b7', octets=5,
             decoded=dict(type='RR', address=3, nr=89, pf=1), first_observed_line_frame=frame+134,
             last_observed_line_frame=frame+134),
    ])
    report = _upstream_ack(result, capture, frame, 89)
    assert report['expected_rr_p0_with_fcs_hex'] == '0101b25113'
    assert report['analog_staged_relative_frames'] == [-1]
    assert report['valid_exact_native_rr_p0_ranges'] == []
    assert report['valid_peer_rr_p1_same_nr_ranges'] == [[134, 134]]
    abort, = report['malformed_prefix_observations']
    assert abort['matching_prefix_octets'] == 4
    assert abort['closed_gate_groups'] == 13
    capture['capture']['gaps'] = 1
    with pytest.raises(ValueError, match='does not match'):
        _upstream_ack(result, capture, frame, 89)
