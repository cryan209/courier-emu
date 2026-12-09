from copy import deepcopy
import json
from pathlib import Path

import pytest

from tools.analyze_rate_gate import analyze, bracket, main


def fixture():
    rows = [dict(epoch=3, cpu_instructions=n, dsp_instructions=n * 2, dsp_cycles=n * 3,
                 codec_primary_frames=n * 4, codec_period=10) for n in range(0, 121, 10)]
    packet = dict(kind='rx_crc_gate', firmware_crc_valid=True, ring_crc_matches_firmware=True,
                  firmware_crc=0xf0b8, ring_crc=0xf0b8, cpu_instructions=75, line_frame=100,
                  decoded=dict(address=1, type='I', ns=7, nr=4))
    seed = dict(signature_verified=True, cpu_instructions=10,
                dsp=dict(instructions=20, cycles=30), dsp_cells={'006f': 8})
    return dict(rom_link_errors=dict(
        rate_trace=dict(signature_verified=True, events=[dict(line_frame=50, snapshots=[seed])]),
        clock_timeline=rows,
        lapm_trace=dict(signature_verified=True, packets=[packet])),
        dsp_bridge=dict(core_codec=dict(sample_rate=100, frame_period=10, rate_programmed=True),
                        dsp_data_events=[dict(address=0x6f, instruction=5, value=8, pc=0),
                                         dict(address=0x6f, instruction=45, value=0, pc=0xf7e1),
                                         dict(address=0x6f, instruction=85, value=8, pc=0x8c9c)]))


def test_clock_bounds_do_not_interpolate_and_first_rx_may_itself_be_an_I_frame():
    report = fixture()
    original = deepcopy(report)
    result = analyze(report)['requests'][0]
    assert report == original
    assert result['gate_closed_seconds'] == dict(lower=0.4, upper=1.2)
    for key in ('first_valid_rx_definitely_after_reopen', 'first_I_definitely_after_reopen'):
        assert result[key]['decoded']['ns'] == 7
        assert result[key]['seconds_after_reopen'] == dict(lower=0.8, upper=1.6)
    assert result['rx_in_reopen_bracket'] == []


def test_delayed_close_counts_only_rx_strictly_inside_the_clock_bounds():
    report = fixture()
    report['dsp_bridge']['dsp_data_events'][1]['instruction'] = 65
    packets = report['rom_link_errors']['lapm_trace']['packets']
    packets[:0] = [dict(packets[0], cpu_instructions=n, frame_sha256=str(n)) for n in (20, 25, 30)]
    result = analyze(report)['requests'][0]
    assert result['request_to_gate_close_seconds'] == dict(lower=.4, upper=1.6)
    assert [p['frame_sha256'] for p in result['valid_rx_definitely_between_request_and_close']] == ['25']
    report['rom_link_errors']['clock_timeline'][1]['codec_period'] = 11
    with pytest.raises(ValueError, match='period changed'):
        analyze(report)


def test_strict_brackets_include_uncertainty_at_equal_instruction_counts():
    rows = fixture()['rom_link_errors']['clock_timeline']
    bounds = bracket(rows, 80, 'dsp_instructions')
    assert bounds['lower']['dsp_instructions'] == 60
    assert bounds['upper']['dsp_instructions'] == 100


def test_rejected_crc_and_cpu_staged_headers_are_not_receive_evidence():
    report = fixture()
    packets = report['rom_link_errors']['lapm_trace']['packets']
    invalid = [dict(packets[0], cpu_instructions=60, firmware_crc_valid=False),
               dict(packets[0], cpu_instructions=61, ring_crc=0),
               dict(packets[0], cpu_instructions=62, kind='tx_staged')]
    packets[:0] = invalid
    result = analyze(report)['requests'][0]
    assert result['first_valid_rx_definitely_after_reopen']['cpu_instructions'] == 75


def test_rx_inside_open_bracket_is_explicitly_ambiguous_not_ordered_as_after_gate():
    report = fixture()
    packets = report['rom_link_errors']['lapm_trace']['packets']
    packets.insert(0, dict(packets[0], cpu_instructions=45))
    result = analyze(report)['requests'][0]
    assert len(result['rx_in_reopen_bracket']) == 1
    assert result['first_I_definitely_after_reopen']['cpu_instructions'] == 75


@pytest.mark.parametrize('case', ['no_watch', 'no_reopen', 'nonmonotonic_clock', 'wrong_epoch',
                                 'unknown_signature', 'period_change', 'no_rate', 'duplicate_write',
                                 'missing_seed_write', 'seed_write_disagrees', 'overlapping_requests', 'boolean_rate'])
def test_unknown_missing_or_inconsistent_evidence_fails_closed(case):
    report = fixture()
    bridge, errors = report['dsp_bridge'], report['rom_link_errors']
    if case == 'no_watch':
        bridge['dsp_data_events'] = []
    elif case == 'no_reopen':
        bridge['dsp_data_events'].pop()
    elif case == 'nonmonotonic_clock':
        errors['clock_timeline'][4]['dsp_instructions'] = 0
    elif case == 'wrong_epoch':
        errors['rate_trace']['events'][0]['snapshots'][0]['dsp']['instructions'] += 2000
    elif case == 'unknown_signature':
        errors['rate_trace']['events'][0]['snapshots'][0]['signature_verified'] = False
    elif case == 'period_change':
        errors['clock_timeline'][5]['codec_period'] = 11
    elif case == 'no_rate':
        bridge['core_codec']['rate_programmed'] = False
    elif case == 'duplicate_write':
        bridge['dsp_data_events'].insert(0, dict(bridge['dsp_data_events'][0]))
    elif case == 'missing_seed_write':
        bridge['dsp_data_events'].pop(0)
    elif case == 'seed_write_disagrees':
        bridge['dsp_data_events'][0]['value'] = 0
    elif case == 'overlapping_requests':
        following = deepcopy(errors['rate_trace']['events'][0])
        following['snapshots'][0].update(cpu_instructions=60, dsp=dict(instructions=120, cycles=180))
        errors['rate_trace']['events'].append(following)
        bridge['dsp_data_events'][1]['instruction'] = 130
        bridge['dsp_data_events'][2]['instruction'] = 170
    elif case == 'boolean_rate':
        bridge['core_codec']['sample_rate'] = True
    with pytest.raises(ValueError):
        analyze(report)


def test_output_creation_is_exclusive(tmp_path, monkeypatch):
    source, target = tmp_path / 'source.json', tmp_path / 'out.json'
    source.write_text(json.dumps(fixture()))
    monkeypatch.setattr('sys.argv', ['analyze_rate_gate', str(source), '--output', str(target)])
    main()
    original = target.read_text()
    with pytest.raises(FileExistsError):
        main()
    assert target.read_text() == original


def test_saved_lapm_only_control_has_a_similar_gate_closure_and_shorter_recovery():
    path = Path('artifacts/imodem-lapm-only-gate-clock/analog-result.json')
    if not path.exists():
        pytest.skip('optional retained LAPM-only gate control')
    result = analyze(json.loads(path.read_text()))['requests'][0]
    assert 0.76 < result['gate_closed_seconds']['lower'] < result['gate_closed_seconds']['upper'] < 0.81
    assert result['rx_in_reopen_bracket'] == []
    assert result['first_valid_rx_definitely_after_reopen']['seconds_after_reopen']['upper'] < 0.04
    assert 3.11 < result['first_I_definitely_after_reopen']['seconds_after_reopen']['lower'] < 3.16


def test_saved_zero_crc_failure_has_a_short_gate_closure_but_long_post_reopen_recovery():
    path = Path('artifacts/imodem-rate-trigger-upstream-bits/analog-result.json')
    if not path.exists():
        pytest.skip('optional retained zero-CRC failure')
    result = analyze(json.loads(path.read_text()))['requests'][0]
    assert 0.78 < result['gate_closed_seconds']['lower'] < result['gate_closed_seconds']['upper'] < 0.83
    assert result['rx_in_reopen_bracket'] == []
    assert result['first_valid_rx_definitely_after_reopen']['decoded']['type'] == 'RR'
    assert result['first_I_definitely_after_reopen']['seconds_after_reopen']['lower'] > 5
