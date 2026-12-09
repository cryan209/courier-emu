import pytest

from tools.imodem_terminal_diagnostics import ImodemTerminalDiagnostics
from tools.probe_imodem_analog_pair import diagnostic_verification, probe_exit_status


def test_guard_queries_and_complete_return_connect_are_required():
    session = ImodemTerminalDiagnostics(100, 10, ['ATI6', 'ATI11'], guard_instructions=20)
    assert session.poll(119, 11, '\r\nCONNECT 33333\r\n') is None
    assert session.poll(120, 12) == '+++'
    assert session.poll(121, 13, '\r\nO') is None
    assert session.poll(122, 14, 'K\r\n') == 'ATI6\r'
    assert session.poll(123, 15) is None  # Earlier OK cannot acknowledge this query.
    assert session.poll(124, 16, 'diagnostics\r\nOK\r\n') == 'ATI11\r'
    assert session.poll(125, 17, 'more diagnostics\r\nOK\r\n') == 'ATO\r'
    assert session.stage == 'returning'
    assert not session.done  # Merely writing ATO was the previous completion bug.
    assert session.poll(126, 18, '\r\nCONNECT 52000/ARQ/x2/LAPM\r') is None
    assert not session.done
    assert session.poll(127, 19, '\n') is None
    assert session.done and session.error is None
    assert [c['text'] for c in session.commands] == ['+++', 'ATI6\r', 'ATI11\r', 'ATO\r']


@pytest.mark.parametrize('stage', ['escaping', 'querying', 'returning'])
def test_each_command_wait_is_bounded_and_cannot_turn_into_success(stage):
    session = ImodemTerminalDiagnostics(0, 0, guard_instructions=0, timeout_frames=5)
    assert session.poll(0, 0) == '+++'
    frame = 0
    for target in ['querying', 'returning']:
        if session.stage == stage:
            break
        frame += 1
        session.poll(frame, frame, '\r\nOK\r\n')
        assert session.stage == target
    session.poll(100, frame + 5)
    assert session.done and session.error == f'timeout while {stage}'
    assert diagnostic_verification(True, session.status(), False, None) is False
    assert probe_exit_status(True, False) == 1


def test_rejected_command_and_capture_bound_fail_closed():
    session = ImodemTerminalDiagnostics(0, 0, guard_instructions=0)
    session.poll(0, 0)
    session.poll(1, 1, '\r\nERROR\r\n')
    assert session.stage == 'failed'
    assert session.poll(2, 2, '\r\nOK\r\n') is None
    other = ImodemTerminalDiagnostics(0, 0)
    other.poll(1, 1, 'x' * 16385)
    assert other.error == 'diagnostic output exceeded capture bound'
    assert len(other.text) == 16384
    other.poll(2, 2, 'x' * 16385)
    assert len(other.text) == 16384


def test_verification_preserves_distinction_between_traffic_and_optional_diagnostics():
    done, failed, returning = (dict(stage=stage, error=None) for stage in ['done', 'failed', 'returning'])
    assert diagnostic_verification(False, None, False, None) is None
    assert diagnostic_verification(True, returning, False, None) is False
    assert diagnostic_verification(True, done, False, None) is True
    assert diagnostic_verification(True, done, True, None) is False
    assert diagnostic_verification(True, done, True, failed) is False
    assert diagnostic_verification(True, done, True, done) is True


def test_saved_full_rate_lapm_only_probe_passes_traffic_and_complete_diagnostics():
    from pathlib import Path
    import json
    path = Path('artifacts/imodem-full-rate-lapm-only-90-diagnostics/result.json')
    if not path.exists():
        pytest.skip('optional retained full-rate LAPM-only control')
    report = json.loads(path.read_text())
    assert report['traffic_verified'] is True
    assert report['diagnostics_verified'] is True
    assert report['no_data_compression_requested'] is True
    assert report['analog_settings'].endswith('&K0')
    assert report['imodem_settings'].endswith('&K0')
    for side in report['traffic']['windows'].values():
        assert side['target_frames'] == 900
        assert side['elapsed_frames'] >= 900
        assert side['max_gap_frames'] <= 50
        assert not side['errors']
    for name in ('imodem_link_diagnostics', 'analog_link_diagnostics'):
        status = report[name]
        assert status['stage'] == 'done' and status['error'] is None
        assert 'NONE' in status['text']
        assert status['text'].endswith('\r\n')
    assert '52000/31200' in report['analog_link_diagnostics']['text']
    assert '31200/52000' in report['imodem_link_diagnostics']['text']


def test_saved_timed_out_analog_query_is_not_a_successful_probe_even_when_traffic_passed():
    from pathlib import Path
    import json
    path = Path('artifacts/imodem-full-rate-lapm-only-90/result.json')
    if not path.exists():
        pytest.skip('optional retained diagnostic timeout')
    report = json.loads(path.read_text())
    assert report['traffic_verified'] is True
    assert report['analog_link_diagnostics']['stage'] == 'failed'
    verified = diagnostic_verification(True, dict(stage='done', error=None), True,
                                       report['analog_link_diagnostics'])
    assert verified is False
    assert probe_exit_status(report['traffic_verified'], verified) == 1
