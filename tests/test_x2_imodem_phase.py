import pytest

from tools.audit_x2_imodem_phase import inspect_writes


def capture():
    rows = [dict(type='bits', frame=f, row=[i, 100 + i, 0, 6, 0, value, 0, 8 if f <= 103 else 2])
            for i, f, value in [(10, 98, 0xecc), (20, 103, 0xecc), (35, 104, 0x9c0), (40, 119, 0x9c8),
                                (50, 120, 0x9c8)]]
    writes = [dict(address=0x6f, value=value, pc=pc, instruction=i)
              for i, pc, value in [(4, 0xabcd, 0xecc), (30, 0xa8d7, 0x9c0), (36, 0x8000, 0x9c8)]]
    program = [0] * 65536
    program[0xa8d5:0xa8d7] = [0x5e80, 0xf9f3]
    return rows, writes, program


def test_gate_is_ordered_between_native_instruction_observations():
    rows, writes, program = capture()
    close, reopen = inspect_writes(rows, writes, 100, program)
    assert close['group_relative_frame_bracket'] == [3, 4]
    assert close['group_instruction_bracket'] == [20, 35]
    assert close['group_width_bracket'] == [8, 2]
    assert close['old'] == '0ecc' and close['new'] == '09c0' and close['gate_changed']
    assert close['prior_program_words'][-2:] == ['5e80', 'f9f3']
    assert reopen['group_relative_frame_bracket'] == [4, 19]


def test_selector_trace_is_ordered_without_claiming_a_gate_change():
    rows, _, program = capture()
    writes = [dict(address=0x32f, value=v, pc=pc, instruction=i)
              for v, pc, i in [(0xba32, 0xba00, 1), (0xb8b6, 0xa550, 31)]]
    change, = inspect_writes(rows, writes, 100, program, address=0x32f)
    assert change['old'] == 'ba32' and change['new'] == 'b8b6'
    assert change['gate_changed'] is None


@pytest.mark.parametrize('change', ['seed', 'middle', 'order'])
def test_auditor_rejects_disagreement_or_missing_provenance(change):
    rows, writes, program = capture()
    if change == 'seed':
        writes.pop(0)
    elif change == 'middle':
        rows[2]['row'][5] ^= 1
    else:
        writes[2]['instruction'] = 5
    with pytest.raises(ValueError):
        inspect_writes(rows, writes, 100, program)
