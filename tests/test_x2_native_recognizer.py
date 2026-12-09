import pytest

from tools.audit_x2_native_recognizer import time_positive_compares, trace_phases


def trace():
    return [dict(pc=pc, op=op, acc=acc) for pc, op, acc in [
        (0xf7e0, 0x5e80, 0),
        *((0xf802, 0xba04, n) for n in (0, 0, 1, 1, 2, 3, 4)),
        (0xf80e, 0x9003, 0), (0xf830, 0x5f60, 0), (0xf830, 0x5f60, 0),
        (0xf836, 0x7e80, 0), (0xf851, 0x5e80, 0),
    ]]


def test_recognizer_keeps_attempts_separate_from_counted_matches():
    report = trace_phases(trace())
    assert report['first_phase_compares'] == 7
    assert report['first_phase_match_count_changes'] == [
        dict(compare_index=i, count=n) for i, n in [(0, 0), (2, 1), (4, 2), (5, 3), (6, 4)]]
    assert report['followup_compare_calls'] == 2


def test_recognizer_marks_evicted_gate_without_guessing_its_time():
    assert trace_phases(trace()[1:])['gate_close_pc_retained'] is False


def test_dates_positive_inputs_by_an_exact_unique_subsequence_only():
    words = [0x22, 0x71c7, 0x38e3, 0x71c7, 0x71c7, 0x71c7, 0x71c7, 0x71f8]
    rows = [dict(pc=0xf7fc if i < 6 else 0xf830, op=0x5f60, acc=0x10000 | word)
            for i, word in enumerate(words)]
    stores = [dict(value=w, instruction=100+i*10) for i, w in enumerate(words)]
    matched = time_positive_compares(rows, stores, 102)
    assert [m['store_instruction_relative_to_marker_first'] for m in matched] == [8, 28, 38, 48, 68]
    with pytest.raises(ValueError, match='uniquely'):
        time_positive_compares(rows, stores+stores, 102)


@pytest.mark.parametrize('defect', ['truncated', 'wrong_opcode', 'ambiguous', 'wrong_count'])
def test_rejects_invalid_native_phase_evidence(defect):
    rows = trace()
    if defect == 'truncated':
        rows.pop()
    elif defect == 'wrong_opcode':
        rows[-2]['op'] = 0
    elif defect == 'ambiguous':
        rows += trace()
    else:
        rows[7]['acc'] = 2
    with pytest.raises(ValueError):
        trace_phases(rows)
