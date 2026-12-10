#!/usr/bin/env python3
"""Track both standalone and piggybacked 403 acknowledgments across x2 promotion."""
from argparse import ArgumentParser
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from courier_emu.nac import NacImage
from courier_emu.v120 import crc16
from tools.analyze_upstream_gate import analyze

SUPERVISORY = {'RR', 'RNR', 'REJ', 'SREJ'}
VA = 0xe5aa
VA_WRITER = 0xaf0cb
VA_SIGNATURE = bytes.fromhex('a2aae52a06a9e5')


def hash_with_fcs(frame):
    return sha256(frame + (crc16(frame) ^ 0xffff).to_bytes(2, 'little')).hexdigest()


def expected_staged_hash(packet):
    kind = packet['decoded']['type']
    if kind == 'I':
        return packet.get('staged_sha256_with_expected_fcs')
    if (kind in SUPERVISORY and packet['header_length'] == 3 and packet['payload_length'] == 0):
        header = bytes.fromhex(packet['header_hex'])
        if len(header) == 3:
            return hash_with_fcs(header)
    return None


def ack_progress(trace):
    packets, states, counts = trace['packets'], trace['states'], trace['counts']
    if len(states) != counts.get('state_change', 0) or counts.get('unexpected_ds_writes_excluded'):
        raise ValueError('incomplete state-change trace for V(A)')
    writes = [w for w in states if w['offset'] == VA]
    packet_times = [p['cpu_retired'] for p in packets]
    write_times = [w['cpu_retired'] for w in writes]
    for times in (packet_times, write_times):
        if any(type(t) is not int for t in times) or any(a > b for a, b in zip(times, times[1:])):
            raise ValueError('nonmonotonic or unavailable retired CPU order')
    result = {}
    for p, low, high in zip(packets, packet_times, packet_times[1:]):
        if (p['kind'] != 'rx_crc_gate' or not p.get('firmware_crc_valid')
                or not p.get('ring_crc_matches_firmware') or 'nr' not in p.get('decoded', {})):
            continue
        between = writes[bisect_right(write_times, low):bisect_left(write_times, high)]
        if len(between) == 1:
            w = between[0]
            if (w['pc_observed'], w['size'], w['value']) == (VA_WRITER+3, 1, p['decoded']['nr']) and w['old'] != w['value']:
                result[low] = {k: w[k] for k in ('line_frame', 'cpu_retired', 'old', 'value')}
    return result


def reframed_copies(original, digest, staged, native, host, *, frame, end, close):
    """Compare the entire payload by rebuilding the old header on a later copy."""
    if not digest or original['decoded']['type'] != 'I':
        return []
    old = original['decoded']
    old_header = bytes.fromhex(original['header_hex'])
    if len(old_header) != 3:
        return []
    matches = []
    for p in staged:
        d = p.get('decoded', {})
        if (p['kind'] != 'tx_staged' or not original['line_frame'] < p['line_frame'] < end
                or d.get('type') != 'I' or (d.get('address'), d.get('ns')) != (old['address'], old['ns'])
                or d.get('nr') == old['nr']):
            continue
        new_digest = expected_staged_hash(p)
        for e in native[new_digest]:
            if (e['last_instruction'] < close or e['last_observed_line_frame'] < p['line_frame']-2
                    or not e.get('complete_hex')):
                continue
            wire = bytes.fromhex(e['complete_hex'])
            if len(wire) < 5 or wire[:3].hex() != p['header_hex'] or hash_with_fcs(old_header+wire[3:-2]) != digest:
                continue
            arrived = [h['line_frame']-frame for h in host[new_digest]
                       if abs(h['line_frame']-e['last_observed_line_frame']) <= 2]
            matches.append(dict(carrier=d, staged_relative_frame=p['line_frame']-frame,
                                peer_pre_gate_end_relative_frame=e['last_observed_line_frame']-frame,
                                peer_cpu_crc_relative_frames=arrived, new_sha256_with_fcs=new_digest))
    return matches


def compare(staged, events, cpu, *, frame, before, after, close, advances=None):
    nearby = [p for p in staged if p['kind'] == 'tx_staged'
              and frame-before <= p['line_frame'] < frame+before
              and 'nr' in p.get('decoded', {})]
    digests = [expected_staged_hash(p) for p in nearby]
    multiplicity = Counter(digests)
    native, host = defaultdict(list), defaultdict(list)
    for e in events:
        if e['crc_valid'] and e['last_observed_line_frame'] < frame+after:
            native[e['frame_sha256']].append(e)
    for p in cpu:
        if (p['kind'] == 'rx_crc_gate' and p.get('firmware_crc_valid')
                and p.get('ring_crc_matches_firmware') and p.get('frame_sha256')):
            host[p['frame_sha256']].append(p)
    witnesses = []
    for p, digest in zip(nearby, digests):
        # Both asynchronous observers drain by line frame. A completion seen
        # more than two observations before staging is not this frame copy.
        hits = [e for e in native[digest] if e['last_observed_line_frame'] >= p['line_frame']-2]
        early = [e for e in hits if not e['closed_gate_groups'] and e['last_instruction'] < close]
        cpu_matches = [p for p in host[digest] if any(abs(p['line_frame']-e['last_observed_line_frame']) <= 2 for e in hits)]
        cpu_hits = [p['line_frame']-frame for p in cpu_matches]
        early_cpu = [c for c in cpu_hits if any(abs(c+frame-e['last_observed_line_frame']) <= 2 for e in early)]
        if digest is None:
            verdict = 'header_only'
        elif multiplicity[digest] != 1 or len(early) > 1:
            verdict = 'ambiguous_repeated_copy'
        elif early and len(early_cpu) == 1:
            verdict = 'exact_before_observed_close_cpu_crc'
        elif early:
            verdict = 'exact_before_observed_close_pre_gate_only'
        elif hits:
            verdict = 'exact_only_at_or_after_observed_close'
        else:
            verdict = 'no_exact_peer_match_in_window'
        witnesses.append(dict(carrier=p['decoded'], staged_relative_frame=p['line_frame']-frame,
                              staged_cpu_retired=p.get('cpu_retired'), header_hex=p['header_hex'],
                              expected_sha256_with_fcs=digest, verdict=verdict,
                              peer_pre_gate_ranges=[[e['first_observed_line_frame']-frame,
                                                     e['last_observed_line_frame']-frame] for e in hits],
                              peer_cpu_crc_relative_frames=sorted(set(cpu_hits)),
                              later_reframed_same_payload=(reframed_copies(p, digest, staged, native, host,
                                  frame=frame, end=frame+after, close=close)
                                  if verdict == 'no_exact_peer_match_in_window' else []),
                              peer_verified_va_advances=([dict(advances[c['cpu_retired']],
                                  crc_arrival_relative_frame=c['line_frame']-frame) for c in cpu_matches
                                  if c['cpu_retired'] in advances] if advances is not None else None)))
    return witnesses


def audit(folder, ack_rom=None):
    p = folder/'result.json'
    raw = p.read_bytes()
    result = json.loads(raw)
    event, = result['analog']['rom_link_errors']['rate_trace']['events']
    if event['tag'] != 0x54 or event['data'] != 12:
        raise ValueError('expected startup-to-final rate request')
    frame, samples = event['line_frame'], result['bridge']['line']['frame_samples']
    before, after = (4000+samples-1)//samples, (52000+samples-1)//samples
    tx = result['analog']['rom_link_errors']['lapm_trace']
    rx = result['imodem']['lapm_trace']
    if not (tx['signature_verified'] and tx['profile'] == '403'
            and rx['signature_verified'] and rx['profile'] == 'imodem'):
        raise ValueError('unverified CPU traces')
    tap = folder/'imodem-upstream-gate.jsonl'
    with tap.open() as stream:
        captured = analyze((json.loads(line) for line in stream), include_complete_frames=True)
    observed = captured['capture']
    retained = result['imodem']['upstream_gate_trace']
    if (captured['direction'] != 'upstream' or observed['pc'] != '84d3' or observed['gaps']
            or any(observed[k] != retained[k] for k in retained)):
        raise ValueError('missing or discontinuous I-modem pre-gate witness')
    closed = next((t for t in observed['transitions'] if not t['open']
                   and frame-before <= t['frame'] < frame+before), None)
    if closed is None or observed['origin_frame'] >= frame-before:
        raise ValueError('capture does not bracket the first closed groups')
    advances = None
    if ack_rom is not None:
        base, flat = NacImage.load(ack_rom).flatten()
        off = VA_WRITER-base
        if off < 0 or flat[off:off+len(VA_SIGNATURE)] != VA_SIGNATURE:
            raise ValueError('unrecognized original I-modem V(A) writer')
        advances = ack_progress(rx)
    witnesses = compare(tx['packets'], captured['events'], rx['packets'], frame=frame, before=before,
                        after=after, close=closed['instructions'], advances=advances)
    return dict(raw_capture_path=str(folder), request_line_frame=frame, line_frame_samples=samples,
                traffic_verified=result['traffic_verified'], diagnostics_verified=result['diagnostics_verified'],
                first_observed_closed_group=closed, staged_ack_carriers=witnesses,
                ack_writer_rom_sha256=sha256(ack_rom.read_bytes()).hexdigest() if ack_rom is not None else None,
                input_sha256={p.name: sha256(raw).hexdigest(), tap.name: sha256(tap.read_bytes()).hexdigest()},
                interpretation='First observed closed receiver group is not the exact demapper switch. '
                               'CPU CRC is not proof of V(A) '
                               'progress. A later copy, including a full payload match with a changed N(R), '
                               'is not original ACK continuity.')


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('capture', type=Path)
    parser.add_argument('--ack-rom', type=Path, help='verify I-modem V(A) updates from the original NAC')
    args = parser.parse_args()
    try:
        print(json.dumps(audit(args.capture, args.ack_rom), indent=2))
    except (OSError, KeyError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
