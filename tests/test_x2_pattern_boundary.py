import pytest

from tools import audit_x2_pattern_boundary as tool


@pytest.fixture
def capture(monkeypatch):
    program, first = [0] * 65536, [0] * 65536
    for pc, words in tool.SIGNATURES.items():
        program[pc:pc+len(words)] = words
    first[0xf7e0], first[0xf80e], first[0xf851] = 121, 181, 191
    result = dict(analog=dict(rom_link_errors={'rate_trace': {'events': [dict(line_frame=10,
        tag=0x54, data=12, capture_complete=True, snapshots=[dict(signature_verified=True,
            dsp_cells={'006f': 8}, dsp={'instructions': 100})])]}}, dsp_bridge={'dsp_writes': [
                dict(address=0x6f, pc=0xf7e1, instruction=120, value=0x08e7),
                dict(address=0x6f, pc=0xf852, instruction=190, value=0x08e3)]}))
    frames = [dict(crc_valid=True, decoded=dict(type='I', ns=27), frame_sha256='a',
                   closing_flag_first_group_instruction=130, last_group_instruction=140)]
    decoded = dict(bit_source='rx', capture_runs=1, unverified_snapshots=0, unsupported_rows=0,
                   decoded_runs=[dict(first_instruction=115, last_instruction=195, events=frames)])
    monkeypatch.setattr(tool, 'analyze', lambda rate: [decoded])
    return result, program, first, decoded


def test_bounds_old_mode_frame_before_pattern_match(capture):
    report = tool.inspect(*capture[:3])
    assert report['promotion_four_match_instruction'] == 180
    assert report['frames'][0]['flag_last_instruction'] == 140
    assert report['gap_to_match_after_last_observed_valid_flag'] == 40


@pytest.mark.parametrize('defect', ['program', 'wrong_epoch', 'gap', 'early_end'])
def test_pattern_match_requires_bound_unambiguous_evidence(capture, defect):
    result, program, first, d = capture
    if defect == 'program':
        program[0xf80e] ^= 1
    elif defect == 'wrong_epoch':
        first[0xf851] += 1
    elif defect == 'gap':
        d['capture_runs'] = 2
    else:
        d['decoded_runs'][0]['last_instruction'] = 179
    with pytest.raises(ValueError):
        tool.inspect(result, program, first)
