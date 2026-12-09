import pytest

from tools.replay_x2_native_drain import FLAG, drain, payload_control
from tools.replay_x2_receive_guard import counterexample_frame
from tools.imodem_receive_boundary import hdlc_events

MARKER = [0xA4000D >> j & 1 for j in range(24)] * 6


def groups(bits):
    return [(i+1, bits[i:i+8]) for i in range(0, len(bits), 8)]


def test_native_confirmation_cuts_at_preceding_idle_not_marker():
    idle = FLAG * 5
    uncertain = [1, 0] * 12
    wire = groups(idle + uncertain + MARKER + [1] * 24)
    result = drain(wire, MARKER, arm=0, confirm=wire[-1][0]+1)
    assert result['verdict'] == 'confirmed_idle_cut'
    assert result['bits'] == idle
    assert result['observed_marker_bit'] == len(idle + uncertain)
    assert result['peak_held_bits'] <= 256


def test_does_not_peek_at_marker_groups_after_confirmation():
    wire = groups(FLAG * 5 + MARKER)
    result = drain(wire, MARKER, arm=0, confirm=wire[-1][0]-1)
    assert result['verdict'] == 'missing_or_ambiguous_marker'
    assert result['bits_seen_at_confirmation'] == len(FLAG) * 5 + len(MARKER) - 8


def test_requires_idle_and_unique_marker_in_entire_held_window():
    bits = [1] * 32 + MARKER
    assert drain(groups(bits), MARKER, arm=0, confirm=len(bits)+2)['verdict'] == 'missing_idle_flags'
    bits = FLAG * 5 + MARKER + MARKER[-24:]
    assert drain(groups(bits), MARKER, arm=0, confirm=len(bits)+2)['verdict'] == 'missing_or_ambiguous_marker'


def test_payload_match_without_confirmation_is_released_intact():
    result = payload_control(MARKER, 256)
    assert result['verdict'] == 'no_native_confirmation'
    assert result['exact_payload_frame_released']
    assert result['held_at_end_bits'] > 0  # Not a flush-at-EOF artifact.


def test_false_positive_earlier_in_same_armed_stream_does_not_eat_data():
    packet, _, frame = counterexample_frame(MARKER)
    idle = FLAG * 8
    lead = [1, 0] * 12
    # The phase of the real detector hit is at a native group boundary,
    # while the earlier false payload hit uses the exact same phase too.
    real_marker = frame + idle + [1] * (-len(frame) % 8) + lead
    all_bits = real_marker + MARKER + [1] * 24
    result = drain(groups(all_bits), MARKER, arm=0, confirm=len(all_bits)+2)
    assert result['verdict'] == 'confirmed_idle_cut'
    assert result['observed_marker_bit'] == len(real_marker)
    assert [e['complete_hex'] for e in hdlc_events(result['bits']) if e['crc_valid']] == [packet.hex()]


@pytest.mark.parametrize('arm,confirm', [(1, 30), (0, 1)])
def test_same_clock_tick_is_not_guessed(arm, confirm):
    with pytest.raises(ValueError, match='ambiguous group order'):
        drain([(1, FLAG)], MARKER, arm=arm, confirm=confirm)
