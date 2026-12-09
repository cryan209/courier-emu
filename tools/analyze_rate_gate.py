"""Bracket native RX-gate writes using retained clock observations, without interpolation.

Input is an analog-result.json with the opt-in 006f DSP write watch and LAPM
trace. Native writes lack epoch tags, so only requests in the final core epoch
are supported. Codec-primary counters are never mixed with frames_clocked.
"""
import argparse
from bisect import bisect_left, bisect_right
import json
import math
from pathlib import Path


COUNTERS = ('cpu_instructions', 'dsp_instructions', 'dsp_cycles', 'codec_primary_frames')


def bracket(rows, value, key):
    values = [r[key] for r in rows]
    low, high = bisect_left(values, value) - 1, bisect_right(values, value)
    if low < 0 or high >= len(rows):
        raise ValueError(f'no strict clock bracket for {key}={value}')
    return {name: {k: rows[index][k] for k in (*COUNTERS, 'epoch', 'codec_period')}
            for name, index in [('lower', low), ('upper', high)]}


def seconds_between(later, earlier, rate):
    return {'lower': max(0, (later['lower']['codec_primary_frames'] -
                             earlier['upper']['codec_primary_frames']) / rate),
            'upper': (later['upper']['codec_primary_frames'] -
                      earlier['lower']['codec_primary_frames']) / rate}


def analyze(report):
    trace = report['rom_link_errors']['rate_trace']
    if trace.get('signature_verified') is not True:
        raise ValueError('unverified rate observer')
    if not trace['events']:
        raise ValueError('no retained rate requests')
    timeline = report['rom_link_errors']['clock_timeline']
    if not timeline:
        raise ValueError('missing clock observations')
    epoch = timeline[-1]['epoch']
    start = len(timeline) - 1
    while start > 0 and timeline[start - 1]['epoch'] == epoch:
        start -= 1
    rows = timeline[start:]
    for key in COUNTERS:
        if any(type(r[key]) is not int or r[key] < 0 for r in rows):
            raise ValueError(f'invalid {key} counter')
        if any(a[key] > b[key] for a, b in zip(rows, rows[1:])):
            raise ValueError(f'nonmonotonic {key} counter in final epoch')
    codec = report['dsp_bridge']['core_codec']
    rate = codec['sample_rate']
    if (not codec['rate_programmed'] or type(rate) not in (int, float)
            or not math.isfinite(rate) or rate <= 0
            or type(codec['frame_period']) is not int or codec['frame_period'] <= 0):
        raise ValueError('missing programmed codec rate')
    writes = [w for w in report['dsp_bridge']['dsp_data_events'] if w['address'] == 0x6f]
    if any(type(w[k]) is not int or w[k] < 0 for w in writes for k in ('instruction', 'value', 'pc')):
        raise ValueError('invalid native gate write')
    if any(w['value'] > 0xffff or w['pc'] > 0xffff for w in writes):
        raise ValueError('invalid native gate word or PC')
    if any(a['instruction'] >= b['instruction'] for a, b in zip(writes, writes[1:])):
        raise ValueError('unordered or ambiguous gate writes')
    lapm = report['rom_link_errors']['lapm_trace']
    if lapm.get('signature_verified') is not True:
        raise ValueError('unverified LAPM observer')
    packets = [p for p in lapm['packets'] if p['kind'] == 'rx_crc_gate'
               and p.get('firmware_crc_valid') is True
               and p.get('ring_crc_matches_firmware') is True
               and p.get('firmware_crc') == 0xf0b8 and p.get('ring_crc') == 0xf0b8
               and p.get('decoded', {}).get('address') in (1, 3)]
    if any(a['cpu_instructions'] > b['cpu_instructions'] for a, b in zip(packets, packets[1:])):
        raise ValueError('unordered RX packets')
    results = []
    for index, event in enumerate(trace['events']):
        if not event.get('snapshots'):
            raise ValueError('request lacks a native seed snapshot')
        seed = event['snapshots'][0]
        if seed.get('signature_verified') is not True or not seed['dsp_cells']['006f'] & 8:
            raise ValueError('request lacks a verified enabled-gate seed')
        origin = bracket(rows, seed['cpu_instructions'], 'cpu_instructions')
        for key, source in [('dsp_instructions', 'instructions'), ('dsp_cycles', 'cycles')]:
            if not origin['lower'][key] <= seed['dsp'][source] <= origin['upper'][key]:
                raise ValueError('request seed does not match final native core epoch')
        previous = [w for w in writes if w['instruction'] <= seed['dsp']['instructions']]
        if not previous or previous[-1]['value'] != seed['dsp_cells']['006f']:
            raise ValueError('gate write watch does not cover and agree with request seed')
        flags, closed, opened = seed['dsp_cells']['006f'], None, None
        for write in writes:
            if write['instruction'] <= seed['dsp']['instructions']:
                continue
            enabled = bool(write['value'] & 8)
            if flags & 8 and not enabled and closed is None:
                closed = write
            elif closed is not None and not flags & 8 and enabled:
                opened = write
                break
            flags = write['value']
        if closed is None or opened is None:
            raise ValueError('no complete gate close/reopen pair after request')
        if index + 1 < len(trace['events']):
            following = trace['events'][index + 1].get('snapshots')
            if not following or opened['instruction'] >= following[0]['dsp']['instructions']:
                raise ValueError('gate interval overlaps or belongs to a later rate request')
        close_clock = bracket(rows, closed['instruction'], 'dsp_instructions')
        open_clock = bracket(rows, opened['instruction'], 'dsp_instructions')
        uncertain_rx = [dict(line_frame=p['line_frame'], cpu_instructions=p['cpu_instructions'],
                             decoded=p['decoded']) for p in packets
                        if open_clock['lower']['cpu_instructions'] <= p['cpu_instructions'] <=
                        open_clock['upper']['cpu_instructions']]
        rx_before_close = [dict(line_frame=p['line_frame'], cpu_instructions=p['cpu_instructions'],
                                decoded=p['decoded'], frame_sha256=p.get('frame_sha256'))
                           for p in packets if origin['upper']['cpu_instructions'] < p['cpu_instructions']
                           < close_clock['lower']['cpu_instructions']]
        result = dict(request_line_frame=event['line_frame'], core_epoch=epoch,
                      request_clock=origin,
                      request_to_gate_close_seconds=seconds_between(close_clock, origin, rate),
                      valid_rx_definitely_between_request_and_close=rx_before_close,
                      rx_in_reopen_bracket=uncertain_rx,
                      close_write=closed, reopen_write=opened,
                      close_clock=close_clock, reopen_clock=open_clock,
                      gate_closed_seconds=seconds_between(open_clock, close_clock, rate))
        last_cpu = open_clock['upper']['cpu_instructions']
        for name, predicate in [('first_valid_rx_definitely_after_reopen', lambda p: True),
                                ('first_I_definitely_after_reopen', lambda p: p['decoded']['type'] == 'I')]:
            packet = next((p for p in packets if p['cpu_instructions'] >
                           open_clock['upper']['cpu_instructions'] and predicate(p)), None)
            result[name] = None
            if packet is not None:
                clock = bracket(rows, packet['cpu_instructions'], 'cpu_instructions')
                result[name] = dict(line_frame=packet['line_frame'], decoded=packet['decoded'],
                                    cpu_instructions=packet['cpu_instructions'], clock=clock,
                                    seconds_after_reopen=seconds_between(clock, open_clock, rate))
                last_cpu = max(last_cpu, clock['upper']['cpu_instructions'])
        end_cpu = last_cpu
        interval = [r for r in rows if origin['lower']['cpu_instructions'] <=
                    r['cpu_instructions'] <= end_cpu]
        if any(r['codec_period'] != codec['frame_period'] for r in interval):
            raise ValueError('codec period changed within analyzed interval')
        results.append(result)
    return dict(codec_sample_rate=rate, requests=results,
                semantics='Strict clock brackets, no interpolation. CPU RX observations are not wire times. '
                          'RX observations inside the reopen bracket cannot be ordered against gate reopening. '
                          'Native write pc is the observer PC, which may follow the writer opcode. '
                          'Missing/unwatched writes cannot establish gate duration.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('analog_result', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = analyze(json.loads(args.analog_result.read_text()))
    with args.output.open('x') as stream:
        json.dump(result, stream, indent=2)
        stream.write('\n')


if __name__ == '__main__':
    main()
