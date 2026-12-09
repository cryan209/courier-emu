import json
from pathlib import Path

import pytest

from tools.analyze_traffic_tail import gap_bound
from tools.imodem_traffic import Traffic, record


def measured(frames, end=900):
    traffic = Traffic('A', end / 10, size=1)
    traffic.start(0)
    for sequence, frame in enumerate(frames):
        traffic.receive(record('O', sequence, 1), frame)
    return traffic.status(end)


def test_earlier_pause_is_excluded_without_changing_original_failure():
    traffic = measured(f for f in range(1, 900) if not 100 <= f < 160)
    assert traffic['max_gap_frames'] == 61
    result = gap_bound(traffic, 300, 900)
    assert result['gap_upper_bound_frames'] == 1
    assert result['original_max_gap_frames'] == 61
    assert traffic['max_gap_frames'] == 61


def test_gap_crossing_subwindow_and_unfinished_tail_are_included():
    traffic = measured([1, 2, 100, 101, 180], end=200)
    result = gap_bound(traffic, 50, 200)
    assert result['gap_upper_bound_frames'] == 79
    assert result['observed_tail_frames'] == 20
    assert gap_bound(traffic, 190, 200)['gap_upper_bound_frames'] == 10


def test_omitted_gaps_cannot_be_treated_as_zero():
    traffic = measured(range(10, 901, 10))
    # The earliest ten worst gaps are all before the selected interval.
    assert all(g['end_frame'] <= 100 for g in traffic['largest_receive_gaps'])
    result = gap_bound(traffic, 300, 900)
    assert result['retained_intersecting_gaps'] == []
    assert result['gap_upper_bound_frames'] == 10


@pytest.mark.parametrize('change', [
    {'largest_receive_gaps': []}, {'max_gap_frames': 999}, {'errors': ['corrupt']},
    {'started': False}, {'elapsed_frames': 100}, {'last_rx_frame': 1000},
])
def test_inconsistent_or_incomplete_summaries_fail_closed(change):
    traffic = measured(range(1, 900))
    with pytest.raises(ValueError):
        gap_bound(traffic | change, 300, 900)


def test_saved_full_rate_tail_does_not_replace_whole_call_failure():
    path = Path('artifacts/imodem-rate-trigger-steady90/result.json')
    if not path.exists():
        pytest.skip('optional retained 90-second pair')
    report = json.loads(path.read_text())
    assert report['traffic_verified'] is False
    windows = report['traffic']['windows']
    assert gap_bound(windows['analog'], 300, 900)['gap_upper_bound_frames'] == 3
    assert gap_bound(windows['imodem'], 300, 900)['gap_upper_bound_frames'] == 8
    assert gap_bound(windows['analog'], 0, 900)['gap_upper_bound_frames'] == 60
