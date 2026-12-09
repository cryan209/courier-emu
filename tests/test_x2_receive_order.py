from types import SimpleNamespace

import pytest

from tools.audit_x2_receive_order import ORDER_SIGNATURES, VR, VR_WRITER_NEXT_PC, inspect_order, verify_receive_order


def capture():
    def packet(retired, frame, ns, expected):
        return dict(kind='rx_crc_gate', cpu_retired=retired, line_frame=frame,
                    decoded=dict(type='I', ns=ns), firmware_crc_valid=True, ring_crc_matches_firmware=True,
                    state_hex=bytes((expected,)).hex(), state_base=VR, frame_sha256=str(ns))

    def advance(retired, frame, old, new):
        return dict(offset=VR, cpu_retired=retired, line_frame=frame, old=old, value=new, size=1,
                    pc_observed=VR_WRITER_NEXT_PC)

    return dict(signature_verified=True, profile='403', counts=dict(state_change=2),
                packets=[packet(11, 1, 127, 127), packet(21, 3, 5, 0),
                         packet(31, 4, 0, 0), packet(41, 5, 1, 1)],
                states=[advance(13, 1, 127, 0), advance(34, 4, 0, 1)])


def test_crc_good_out_of_order_packet_does_not_advance_receive_sequence():
    report = inspect_order(capture(), 0, 5)
    assert [r['ns'] for r in report['confirmed']] == [127, 0]
    assert [(r['ns'], r['expected_ns']) for r in report['out_of_order']] == [(5, 0)]
    assert not report['uncertain']


@pytest.mark.parametrize('defect', ['other_writer', 'tied_to_next_hook', 'failed_crc'])
def test_only_crc_qualified_advances_at_original_writer_are_counted(defect):
    trace = capture()
    if defect == 'other_writer':
        trace['states'][1]['pc_observed'] += 1
    elif defect == 'tied_to_next_hook':
        trace['states'][1]['cpu_retired'] = trace['packets'][-1]['cpu_retired']
    else:
        trace['packets'][2]['ring_crc_matches_firmware'] = False
    report = inspect_order(trace, 0, 5)
    assert [r['ns'] for r in report['confirmed']] == [127]
    assert [r['ns'] for r in report['uncertain']] == ([] if defect == 'failed_crc' else [0])


def test_requires_full_state_and_verified_original_receive_compare():
    trace = capture()
    trace['counts']['state_change'] += 1
    with pytest.raises(ValueError, match='incomplete'):
        inspect_order(trace, 0, 5)
    verify_receive_order(SimpleNamespace(at=lambda pc, size: ORDER_SIGNATURES[pc]))
    with pytest.raises(ValueError, match='unrecognized'):
        verify_receive_order(SimpleNamespace(at=lambda pc, size: bytes(size)))
