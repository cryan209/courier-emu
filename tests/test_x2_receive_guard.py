from tools.replay_x2_receive_guard import counterexample, replay


def test_releases_whole_old_groups_but_not_marker_even_when_last_group_is_wide():
    prefix = [1, 0, 0, 1, 1]
    marker = [0, 1, 1, 0, 1, 0]
    observed = replay([prefix, marker[:3], marker[3:] + [1, 1]], marker)
    assert observed == dict(bits=prefix, consumed_bits=13, peak_buffer_bits=8,
                            detected=True, marker_starts_after_bits=len(prefix))


def test_does_not_flush_an_unverified_capture_end():
    observed = replay([[1, 1], [0, 1]], [0] * 4)
    assert not observed['detected']
    assert observed['bits'] == [1, 1]


def test_real_marker_can_appear_in_well_formed_crc_valid_payload():
    pattern = [0xA4000D >> j & 1 for j in range(24)] * 6
    evidence = counterexample(pattern)
    assert evidence['intact_frame_crc_valid']
    assert evidence['detected']
    assert evidence['marker_starts_after_bits'] == 32
    assert not evidence['guarded_frame_crc_valid']
