import pytest

from tools.audit_x2_paced_receive import native_cpu_clock, report_frames


def test_same_core_snapshots_tighten_clock_without_using_equal_samples():
    timeline = [dict(dsp_instructions=10, cpu_instructions=100),
                dict(dsp_instructions=20, cpu_instructions=200)]
    snapshots = [dict(dsp={'instructions': 15}, cpu_instructions=150),
                 dict(dsp={'instructions': 17}, cpu_instructions=165)]
    clock = native_cpu_clock(timeline, snapshots)
    assert clock(15) == {'lower': {'cpu_instructions': 100}, 'upper': {'cpu_instructions': 165}}
    assert clock(16)['lower']['cpu_instructions'] == 150
    with pytest.raises(ValueError, match='strict'):
        clock(10)
    snapshots[1]['cpu_instructions'] = 140
    with pytest.raises(ValueError, match='monotonic'):
        native_cpu_clock(timeline, snapshots)


def test_replay_needs_hash_clock_and_ordered_progress_for_a_preserved_original():
    def event(key, ns, inst):
        return dict(frame_sha256=key, crc_valid=True, decoded={'type': 'I', 'ns': ns},
                    closing_flag_first_group_instruction=inst-1, last_group_instruction=inst)

    def packet(key, cpu, retired):
        return dict(frame_sha256=key, cpu_instructions=cpu, cpu_retired=retired, line_frame=20)

    rows = report_frames([event(k, ns, inst) for ns, (k, inst) in enumerate(
        [('a', 100), ('b', 102), ('c', 104), ('d', 106), ('e', 150), ('f', 154)])],
        {'a': 1, 'b': 1, 'c': 1, 'd': 1, 'e': 1, 'f': 2}, arm=80, last=120,
        packet_rows=[packet('a', 210, 10), packet('b', 211, 11), packet('c', 204, 12), packet('d', 301, 13)],
        confirmed={10: {'cpu_instructions': 214}, 11: {'cpu_instructions': 300},
                   12: {'cpu_instructions': 212}, 13: {'cpu_instructions': 310}},
        clock=lambda inst: {'upper': {'cpu_instructions': inst+100}}, reopen=300)
    assert [r['status'] for r in rows] == ['original_advanced_vr', 'crc_without_verified_progress',
        'uncertain_clock_order', 'no_original_cpu_match', 'not_fed_by_aged_path']