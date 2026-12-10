from pathlib import Path

import pytest

from courier_emu.dsp import NativeC5x
from courier_emu.images import load_image
from courier_emu.v120 import crc16
from tools.replay_x2_native_banks import configure, frames, replay
from tools.replay_x2_native_drain import FLAG
from tools.replay_x2_receive_guard import counterexample_frame
from tools.replay_x2_tail_isolation import isolate, prepare_tail, publish


def test_keep_prefix_of_held_words_through_verified_close_only():
    msg = b'old-mode payload'
    fcs = (crc16(msg) ^ 0xffff).to_bytes(2, 'little')
    wire = list(msg+fcs)
    aged = wire[:8]
    tail = [*wire[8:], 0xff00, 0xff00, 0xff00]
    cut, unclosed = prepare_tail(aged, tail)
    assert not unclosed
    assert cut == tail[:-2]
    assert frames(aged+cut) == [msg+fcs]
    for invalid in ([*wire[8:], 0xff01], [*wire[8:-1], wire[-1] ^ 1, 0xff00]):
        assert prepare_tail(aged, invalid) == ([], True)
    assert prepare_tail(wire+[0xff00], [0xff00]*8) == ([], False)


@pytest.fixture(scope='module')
def rom():
    root = Path(__file__).resolve().parents[1]
    path = root/'dumps/courier-board-21210-capture-403/courier-board.rom'
    if not path.is_file():
        pytest.skip('original 403 image unavailable')
    return load_image(path).dsp_program_segments()[0]


def test_old_continuation_resumes_in_fresh_core_without_new_mode_state(rom):
    packet, _, bits = counterexample_frame([0xA4000D >> j & 1 for j in range(24)]*6)
    bits += FLAG * 16
    groups = [bits[i:i+8] for i in range(0, len(bits), 8)]
    result = isolate(rom, groups, 11, [packet])
    assert result['aged_ends_mid_frame'] and result['shadow_words_exact']
    assert result['crc_valid_aged_frames'] == 0 and result['cases'][0]['exact_ordered_frames']
    assert result['trailing_words_not_published'] > 0
    assert not result['cases'][-1]['complete']
    with pytest.raises(ValueError, match='unrecognized old HDLC continuation'):
        replay(rom, groups, tail_group=0, tail_service='credit', initial_state=[0, 0, 0, 0x8309])


@pytest.mark.parametrize('period', [1, 6, 8, None])
def test_separate_native_publisher_does_not_overwrite_or_fake_cpu_service(rom, period):
    words = [*range(13), 0xff00]
    with NativeC5x.from_program(*rom) as core:
        configure(core)
        result = publish(core, words, period=period, deadline=32, cursor=5)
    if period is None:
        assert result['words_posted'] == 6  # Credit exhausted at the wrap.
        assert result['words_unacknowledged'] == 6
        assert result['words_unpublished'] == len(words)-6
        assert result['stalls'] == 26 and result['delivered_words'] == []
        assert not result['complete']
    else:
        assert result['complete'] and result['delivered_words'] == words
        assert (result['stalls'] > 0) == (period > 6)
        assert result['words_unpublished'] == result['words_unacknowledged'] == 0