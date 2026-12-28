import pytest

from tools.probe_quad_analog_pair import (
    BLOCK_SIZE, check_asymmetric, first_difference, full_capture, online_bytes, parse_args, payloads, summarize,
)


def test_online_bytes_only_removes_parity_from_result_codes():
    header = bytes(b | 0x80 for b in b"\r\nOK\r\n\r\nCONNECT 33333/ARQ/x2/LAPM\r\n")
    payload = bytes(range(256)) + b"\r\nCONNECT 0\r\n\x00\xff"
    assert online_bytes(header + payload) == payload
    assert online_bytes(header[:-1]) == b""
    assert online_bytes(b"DISCONNECT\r\n" + bytes(range(256))) == b""


def reports():
    summary = {"analog_connect": "CONNECT 53333/ARQ/x2/LAPM",
               "quad_connect": "CONNECT 33333/ARQ/x2/LAPM",
               "analog_terminal": "CONNECT 53333/ARQ/x2/LAPM\r\nPAYLOAD",
               "payload_checks": {"analog_to_quad": True, "quad_to_analog": True}}
    analog = {"error": None, "dsp_bridge": {"error": None, "line": {"frames": 3000},
              "line_service": {"rx_empty_connected": 0}}, "online_mode": True}
    quad = {"error": None, "x2_status_inputs": {"8954": 1}, "peek": {"8311": "04"},
            "endpoint": {"pcm_rx_underruns": 0, "media_peer": {"frames": 3000}}, "host_serial": {"overruns": 0},
            "terminal": "CONNECT 33333/ARQ/x2/LAPM\r\nPAYLOAD"}
    return summary, analog, quad


@pytest.mark.parametrize('extra', [['--binary-blocks', '0'], ['--binary-blocks', '2049'],
                                   ['--binary-blocks', '2', '--binary'],
                                   ['--binary-blocks', '2', '--analog-send', 'A'],
                                   ['--min-receiver-seconds', '30'],
                                   ['--binary-blocks', '2', '--min-receiver-seconds', '-1'],
                                   ['--load-factor', '2'], ['--binary-blocks', '2', '--load-factor', '0'],
                                   ['--binary-blocks', '2', '--load-factor', '21']])
def test_invalid_block_requests_are_rejected(extra):
    with pytest.raises(SystemExit):
        parse_args(['--output', 'unused', *extra])


@pytest.mark.parametrize('extra,level', [
    ([], 'stored'), (['--binary'], 'stored'), (['--binary-blocks', '10'], '8'),
    (['--binary-blocks', '10', '--analog-tx-level', 'stored'], 'stored'),
    (['--binary-blocks', '10', '--analog', 'other.rom'], 'stored'),
    (['--binary-blocks', '10', '--analog-tx-level', '12'], '12'),
])
def test_factory_level_default_is_scoped_to_paced_403_traffic(extra, level):
    assert parse_args(['--output', 'unused', *extra]).analog_tx_level == level


def test_block_plan_is_repeatable_distinct_and_extends_worker_budgets():
    args = parse_args(['--output', 'unused', '--binary-blocks', '36'])
    chunks, quad, interval = payloads(args)
    assert payloads(args) == (chunks, quad, interval)
    assert len(chunks) == 36 and all(len(chunk) == BLOCK_SIZE for chunk in chunks)
    assert len(quad) == 36 * BLOCK_SIZE
    assert len(set(chunks + [quad[i:i+BLOCK_SIZE] for i in range(0, len(quad), BLOCK_SIZE)])) == 72
    assert args.line_frames * args.frame_ms == 112_000
    assert args.quad_instructions > 400_000_000
    assert args.analog_instructions > 450_000_000
    limited = parse_args(['--output', 'unused', '--binary-blocks', '36', '--line-frames', '50',
                          '--quad-instructions', '123'])
    assert limited.line_frames == 50 and limited.quad_instructions == 123


def test_higher_load_preserves_payload_and_short_last_burst():
    options = ['--output', 'unused', '--binary-blocks', '65']
    paced, quad, interval = payloads(parse_args(options))
    args = parse_args([*options, '--load-factor', '6'])
    bursts, accelerated, short_interval = payloads(args)
    assert len(bursts) == 11 and len(bursts[-1]) == 5 * BLOCK_SIZE
    assert b''.join(bursts) == b''.join(paced) and accelerated == quad
    assert short_interval == interval // 6
    assert args.line_frames == 3950  # 39 seconds for 33,280 bytes over the 9600-baud DTE
    faster = parse_args([*options, '--load-factor', '6', '--analog-online-baud', '38400'])
    assert faster.line_frames == 3100


def test_fast_host_budget_allows_slower_upstream_drain():
    args = parse_args(['--output', 'unused', '--binary-blocks', '1000', '--load-factor', '16',
                       '--analog-online-baud', '38400', '--quad-attention-baud', '115200', '--quad-fixed-dte'])
    assert args.line_frames == 12250
    assert args.quad_fixed_dte and args.quad_attention_baud == 115200
    slow = parse_args(['--output', 'unused', '--binary-blocks', '1000', '--load-factor', '16',
                       '--analog-online-baud', '38400', '--quad-fixed-dte', '--quad-hardware-flow'])
    assert slow.quad_hardware_flow and slow.line_frames == 31350


def block_reports():
    args = parse_args(['--output', 'unused', '--binary-blocks', '2'])
    chunks, downstream, _ = payloads(args)
    upstream = b''.join(chunks)
    _, analog, quad = reports()
    header = b'\r\nCONNECT 33333/ARQ/x2/LAPM\r\n'
    analog.update(serial_hex=(header + downstream).hex(), serial_input_remaining=0,
                  serial_frame_progress=[[f, len(header) + n] for f, n in
                                         [(90, 0), (110, 128), (150, 256), (210, 768), (280, 1024)]])
    quad.update(terminal_hex=(header + upstream).hex(), terminal=header.decode('ascii') +
                bytes(b & 127 for b in upstream).decode('ascii'), active_framing=0, input_remaining=0,
                payload_progress=[{'frame': f, 'sent': tx, 'terminal_bytes': len(header) + rx}
                                  for f, tx, rx in [(100, 0, 0), (101, 1, 0), (106, 10, 1),
                                                    (180, 512, 512), (260, 1024, 1024), (300, 1024, 1024)]])
    return args, analog, quad, upstream, downstream


def test_file_capture_checks_all_bytes_beyond_diagnostic_limit(tmp_path):
    args, analog, quad, _, _ = block_reports()
    args.binary_blocks = 256
    chunks, downstream, _ = payloads(args)
    upstream = b''.join(chunks)
    header = b'\r\nCONNECT 33333/ARQ/x2/LAPM\r\n'
    analog['serial_frame_progress'] = [[110, len(header) + 100], [210, len(header) + len(downstream)]]
    quad['payload_progress'][-1].update(sent=len(downstream), terminal_bytes=len(header) + len(upstream))
    for report, key, boot, data in [(analog, 'serial_hex', b'', downstream),
                                    (quad, 'terminal_hex', b'\x55\xaa\0', upstream)]:
        raw = boot + header + data
        report.update(serial_bytes_total=len(raw), serial_truncated=True, terminal_offset=len(boot))
        report[key] = raw[len(boot):65536].hex()
        (tmp_path / key).write_bytes(raw)
    a = full_capture(analog, tmp_path / 'serial_hex', 'serial_hex')
    q = full_capture(quad, tmp_path / 'terminal_hex', 'terminal_hex')
    result = summarize(args, a, q, upstream, downstream)
    assert result['x2_data_verified']
    assert result['quad_terminal'] == header.decode()
    assert analog['serial_truncated'] and quad['serial_truncated']
    raw = bytearray((tmp_path / 'terminal_hex').read_bytes())
    raw[-1] ^= 0x80
    (tmp_path / 'terminal_hex').write_bytes(raw)
    q = full_capture(quad, tmp_path / 'terminal_hex', 'terminal_hex')
    result = summarize(args, a, q, upstream, downstream)
    assert not result['x2_data_verified']
    assert result['first_difference']['analog_to_quad'] == len(upstream) - 1


@pytest.mark.parametrize('change', ['short', 'extra', 'wrong_prefix', 'wrong_offset', 'missing_flag'])
def test_inconsistent_file_evidence_is_rejected(tmp_path, change):
    raw = b'bootdata'
    report = dict(terminal_offset=4, serial_bytes_total=len(raw), serial_truncated=True,
                  terminal_hex=b'da'.hex())
    if change == 'short':
        raw = raw[:-1]
    elif change == 'extra':
        raw += b'!'
    elif change == 'wrong_prefix':
        raw = b'bootData'
    elif change == 'wrong_offset':
        report['terminal_offset'] = -1
    else:
        report['serial_truncated'] = False
    path = tmp_path / 'capture'
    path.write_bytes(raw)
    with pytest.raises(ValueError):
        full_capture(report, path, 'terminal_hex')


def test_first_difference_reports_high_bit_corruption_and_incomplete_or_extra_tails():
    assert first_difference(b'abc', b'abc') is None
    assert first_difference(b'abc', b'a\xe2c') == 1
    assert first_difference(b'abc', b'ab') == 2
    assert first_difference(b'abc', b'abcd') == 3


def test_minimum_activity_counts_only_shared_receiver_frames():
    args, *data = block_reports()
    args.min_receiver_seconds = 3
    assert summarize(args, *data)['x2_data_verified']
    args.min_receiver_seconds = 4
    result = summarize(args, *data)
    assert not result['x2_data_verified']
    assert 'shared receiver activity' in result['verification_failure']


def test_paced_activity_excludes_connect_header_and_idle_tail():
    summary = summarize(*block_reports())
    assert summary['x2_negotiated'] and summary['x2_data_verified']
    assert summary['quad_dte']['to_quad']['span_ms'] == (260 - 101) * 20
    assert summary['quad_dte']['from_quad']['span_ms'] == (260 - 106) * 20
    assert summary['quad_dte']['from_quad']['max_gap_ms'] == 1600
    assert summary['quad_dte']['overlap_ms'] == (260 - 106) * 20
    assert summary['received_bytes'] == {'analog': 1024, 'quad': 1024}
    assert summary['analog_terminal'].endswith('LAPM\r\n')
    window = summary['receiver_window']
    # Count only deliveries in shared buckets 110..260 (both edges inclusive).
    assert window['duration_ms'] == 151 * 20
    assert window['downstream']['bytes'] == 768  # exclude downstream drain at 280
    assert window['upstream']['bytes'] == 1023  # exclude early byte at 106
    assert window['downstream']['payload_bps'] == round(768 * 8000 / 3020)


def test_rate_bins_exclude_partial_tail_and_include_empty_buckets():
    args, analog, quad, upstream, downstream = block_reports()
    args.frame_ms = 100
    window = summarize(args, analog, quad, upstream, downstream)['receiver_window']
    # Frames 110..209 exclude the first upstream byte and frame 210 onward.
    assert window['ten_second_rates'] == [dict(first_frame=110, downstream_bps=205, upstream_bps=409)]


def test_ring_overflow_is_distinct_from_a_uart_overrun():
    args, analog, quad, upstream, downstream = block_reports()
    quad.update(terminal_ring_drops=0, terminal_cts_pauses=2)
    result = summarize(args, analog, quad, upstream, downstream)
    assert result['x2_data_verified'] and result['quad_cts_pauses'] == 2
    quad['terminal_ring_drops'] = 2267
    result = summarize(args, analog, quad, upstream, downstream)
    assert result['x2_negotiated'] and not result['x2_data_verified']
    assert 'dropped 2267 DTE bytes' in result['verification_failure']


def test_corrupt_tail_reports_prefix_only_and_never_passes():
    args, analog, quad, upstream, downstream = block_reports()
    raw = bytearray.fromhex(analog['serial_hex'])
    raw[-100] ^= 1
    analog['serial_hex'] = raw.hex()
    result = summarize(args, analog, quad, upstream, downstream)
    assert not result['x2_data_verified'] and result['receiver_window'] is None
    assert result['matched_prefix_window']['downstream']['bytes'] == 768
    raw[-600] ^= 1
    analog['serial_hex'] = raw.hex()
    result = summarize(args, analog, quad, upstream, downstream)
    assert result['matched_prefix_window']['downstream']['bytes'] == 424
    assert result['matched_prefix_window']['last_frame'] == 210


@pytest.mark.parametrize('fault', ['no_samples', 'late', 'incomplete', 'stall', 'backwards', 'regression'])
def test_sender_progress_cannot_substitute_for_receiving_terminal(fault):
    args, analog, quad, upstream, downstream = block_reports()
    samples = analog['serial_frame_progress']
    if fault == 'no_samples':
        samples.clear()
    elif fault == 'late':
        for row in samples:
            row[0] += 200
    elif fault == 'stall':
        samples[-1][0] += 300
    elif fault == 'backwards':
        samples[2][0] = samples[1][0] - 1
    elif fault == 'regression':
        samples[2][1] = samples[1][1] - 1
    else:
        samples.pop()
    result = summarize(args, analog, quad, upstream, downstream)
    assert all(result['payload_checks'].values())
    assert not result['x2_data_verified']
    assert 'receiver' in result['verification_failure']


@pytest.mark.parametrize('fault', ['stall', 'bit', 'missing', 'undrained', 'parity', 'overrun', 'truncated'])
def test_negotiation_is_distinct_from_sustained_binary_success(fault):
    args, analog, quad, upstream, downstream = block_reports()
    if fault == 'stall':
        quad['payload_progress'][-2]['frame'] = 440
        quad['payload_progress'][-1]['frame'] = 500
    elif fault == 'bit':
        raw = bytearray.fromhex(analog['serial_hex'])
        raw[-1] ^= 128
        analog['serial_hex'] = raw.hex()
    elif fault == 'missing':
        quad['payload_progress'] = []
    elif fault == 'undrained':
        analog['serial_input_remaining'] = 1
    elif fault == 'parity':
        quad['active_framing'] = 3
    elif fault == 'overrun':
        analog['serial_uart'] = {'transmit_overruns': 1}
    else:
        quad['serial_truncated'] = True
    result = summarize(args, analog, quad, upstream, downstream)
    assert result['x2_negotiated'] and not result['x2_data_verified']
    assert result['verification_failure']


def test_asymmetric_rates_need_not_be_equal():
    check_asymmetric(*reports())


@pytest.mark.parametrize("role", ["quad", "analog"])
@pytest.mark.parametrize("result", [None, "CONNECT 64000/DIGITAL", "CONNECT 33600/ARQ/V34/LAPM"])
def test_fallback_and_transparent_digital_are_not_x2(role, result):
    pair = reports()
    pair[0][role + "_connect"] = result
    with pytest.raises(AssertionError):
        check_asymmetric(*pair)


@pytest.mark.parametrize("side", ["analog", "quad"])
def test_requested_media_boundary_must_be_reached(side):
    summary, analog, quad = reports()
    summary["line_frames_requested"] = 3001
    (analog["dsp_bridge"]["line"] if side == "analog"
     else quad["endpoint"]["media_peer"])["frames"] = 3001
    with pytest.raises(AssertionError, match="duration"):
        check_asymmetric(summary, analog, quad)


def test_connected_analog_underruns_are_not_ignored():
    summary, analog, quad = reports()
    analog["dsp_bridge"]["line_service"]["rx_empty_connected"] = 1
    with pytest.raises(AssertionError, match="underrun"):
        check_asymmetric(summary, analog, quad)


def test_symmetric_x2_does_not_satisfy_asymmetric_test():
    pair = reports()
    pair[2]["x2_status_inputs"]["8954"] = 4
    with pytest.raises(AssertionError, match="symmetric"):
        check_asymmetric(*pair)


@pytest.mark.parametrize("kind", ["missing_payload", "quad_carrier", "analog_carrier",
                                  "uart", "pcm", "cpu", "dsp", "no_carrier"])
def test_data_integrity_and_health_are_required(kind):
    summary, analog, quad = reports()
    if kind == "missing_payload":
        summary["payload_checks"]["quad_to_analog"] = False
    elif kind == "quad_carrier":
        quad["peek"]["8311"] = "00"
    elif kind == "analog_carrier":
        analog["online_mode"] = False
    elif kind == "uart":
        quad["host_serial"]["overruns"] = 1
    elif kind == "pcm":
        quad["endpoint"]["pcm_rx_underruns"] = 1
    elif kind == "cpu":
        quad["error"] = "failed"
    elif kind == "dsp":
        analog["dsp_bridge"]["error"] = "failed"
    else:
        quad["terminal"] += "\r\nNO CARRIER\r\n"
    with pytest.raises(AssertionError):
        check_asymmetric(summary, analog, quad)
