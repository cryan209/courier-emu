from pathlib import Path

import pytest

from courier_emu.images import load_image
from tools.replay_x2_native_banks import frames, replay, tight_control
from tools.replay_x2_receive_guard import counterexample_frame

MARKER = [0xA4000D >> b & 1 for b in range(24)] * 6


@pytest.fixture(scope='module')
def resident():
    path = Path('dumps/courier-board-21210-capture-403/courier-board.rom')
    if not path.is_file():
        pytest.skip('original 403 resident ROM unavailable')
    return load_image(path).dsp_program_segments()[0]


def test_native_deframer_retains_a_complete_group_aligned_payload(resident):
    packet, _, wire = counterexample_frame(MARKER)
    groups = [wire[i:i+8] for i in range(0, len(wire), 8)]
    result = replay(resident, groups, tail_group=0, tail_service='credit')
    assert result['full_bank_group_attempts'] == 0
    assert frames(result['words']) == [packet]
    assert 0xfe00 in result['words'] and 0xff00 in result['words']


def test_same_original_routine_cannot_publish_when_stock_gate_is_closed(resident):
    _, _, wire = counterexample_frame(MARKER)
    groups = [wire[i:i+8] for i in range(0, len(wire), 8)]
    result = replay(resident, groups, tail_group=0, tail_service='credit', gate_closes_after=0)
    assert result['gate_closed']
    assert result['words'] == []


def test_guest_bank_exhaustion_is_visible_even_with_a_valid_original_frame(resident):
    report = tight_control(resident, MARKER)
    assert report['credit']['exact_ordered_frames']
    assert report['withhold']['peak_occupied_banks'] == 6
    assert report['withhold']['full_bank_group_attempts'] > 0
    assert report['withhold']['crc_valid_frames'] == 0