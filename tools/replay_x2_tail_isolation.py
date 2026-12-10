#!/usr/bin/env python3
"""Replay a qualified 403 held tail with separate deframer and bank publisher."""
from argparse import ArgumentParser
from hashlib import sha256
from itertools import chain
import json
from pathlib import Path
import re
import struct

from courier_emu.dsp import NativeC5x
from courier_emu.images import load_image
from courier_emu.v120 import crc16
from tools.audit_x2_downstream_transition import load
from tools.replay_x2_native_banks import (BANK_FIRST, BANK_MASK, BANKS, configure, frames,
                                         qualified_input, replay)
from tools.replay_x2_native_drain import RESERVE_BITS, assess

PUBLISH = 0x218
PUBLISH_RETURN = PUBLISH+4


def collect(core, cursor):
    words = []
    for _ in range(BANKS):
        if not core.data_channel_status() & (0x100 << cursor):
            break
        words.append(core.io_output(BANK_FIRST+cursor))
        core.ack_data_channels(1 << cursor)
        cursor = (cursor+1) % BANKS
    if core.data_channel_status() & BANK_MASK:
        raise ValueError('native bank sequence has a hole')
    return words, cursor


def prepare_tail(aged, held):
    """Keep native words through the last CRC-valid close, not trailing idle.

    Start with the original aged prefix, including any partial frame the
    host has already consumed. Never reinterpret an abort as a close.
    """
    last = 0
    data = bytearray()
    for i, word in enumerate(chain(aged, held)):
        if word <= 0xff:
            data.append(word)
        else:
            if word == 0xff00 and len(data) >= 4 and crc16(data) == 0xf0b8:
                last = i+1
            data.clear()
    keep = max(0, last-len(aged))
    # A carried partial frame without a verified close cannot be declared
    # safe to splice to a new-mode publisher. Report it, even if nothing
    # would otherwise be emitted.
    aged_partial = bool(aged and aged[-1] < 0x100)
    return held[:keep], aged_partial and not keep


def publish(core, words, *, period, deadline, cursor):
    """At most one native 8320 word per tick, and never overwrite a bank.

    A periodic reader is a modeled CPU, not a replay of real IRQ service.
    No service is represented by period=None. At the deadline retain any
    remaining words and report incompleteness; this is not a live fallback.
    """
    if (period is not None and period < 1) or deadline < 0 or not 0 <= cursor < BANKS:
        raise ValueError('invalid publisher schedule')
    core.load_program(struct.pack('<6H', 0xbc06, 0x8b89, 0x7a80, 0x8320,
                                  0x7980, PUBLISH_RETURN), PUBLISH)
    core.set_data(0x0327, BANK_FIRST+cursor)
    core.set_data(0x037b, 1)
    posted = stalls = peak = delivered_at = 0
    delivered = []
    ticks = 0
    for ticks in range(1, (deadline if words else 0)+1):
        if period and ticks % period == 0:
            batch, cursor = collect(core, cursor)
            if batch:
                delivered_at = ticks
                delivered.extend(batch)
        if posted < len(words):
            bank = core.data(0x0327)-BANK_FIRST
            if not 0 <= bank < BANKS:
                raise ValueError('unexpected native publish cursor')
            credit = 0x100 << bank
            if core.data_channel_status() & credit:
                stalls += 1
            else:
                before = core.data_channel_status() & BANK_MASK
                core.set_data(0x0320, words[posted])
                core.set_pc(PUBLISH)
                core.step(256)
                after = core.data_channel_status() & BANK_MASK
                if (core.state()['pc'] != PUBLISH_RETURN or after != (before | credit)
                        or core.data(0x0327) != BANK_FIRST+(bank+1) % BANKS):
                    raise ValueError('8320 failed to publish exactly one credited word')
                posted += 1
                peak = max(peak, after.bit_count())
        if len(delivered) == len(words):
            break
    if delivered != words[:len(delivered)]:
        raise ValueError('publisher changed the native word order')
    return dict(delivered_words=delivered, words_posted=posted, ticks=ticks,
                last_service_tick=delivered_at, stalls=stalls, peak_occupied_banks=peak,
                words_unpublished=len(words)-posted, words_unacknowledged=posted-len(delivered),
                complete=len(delivered) == len(words))


def isolate(program, groups, tail_start, expected):
    # Save only the old deframer's continuation and partial-octet state.
    # A fresh core receives the held groups. Its private bank cursor starts
    # over; the independent publisher below resumes the original cursor.
    prefix = replay(program, groups[:tail_start], tail_group=tail_start,
                    tail_service='credit', save_state=True)
    aged, initial = prefix['words'], prefix['deframer_state']
    held = replay(program, groups[tail_start:], tail_group=0,
                  tail_service='credit', initial_state=initial)['words']
    full = replay(program, groups, tail_group=tail_start, tail_service='credit')['words']
    if aged+held != full or frames(full) != expected:
        raise ValueError('isolated continuation did not reproduce the uninterrupted native deframer')
    pending, unclosed = prepare_tail(aged, held)
    if unclosed or frames(aged+pending) != expected:
        raise ValueError('held tail has no safe verified closure')
    budget = len(groups)-tail_start  # one slot per held group in the permissive component control
    cases = []
    for period in (1, 3, 6, 7, 16, None):
        with NativeC5x.from_program(*program) as publisher:
            configure(publisher)
            r = publish(publisher, pending, period=period, deadline=budget, cursor=len(aged) % BANKS)
        delivered = frames(aged+r.pop('delivered_words'))
        cases.append(dict(service_period_ticks=period, exact_ordered_frames=delivered == expected,
                          crc_valid_frames=len(delivered), **r))
    return dict(aged_words=len(aged), aged_ends_mid_frame=bool(aged and aged[-1] < 256),
                old_deframer_state_0323_to_0326=initial, shadow_words_exact=True,
                crc_valid_aged_frames=len(frames(aged)), crc_valid_expected_frames=len(expected),
                recovered_tail_crc_sha256=[sha256(p).hexdigest() for p in expected[len(frames(aged)):]],
                isolated_held_words=len(held), words_through_last_valid_close=len(pending),
                trailing_words_not_published=len(held)-len(pending), deadline_ticks=budget, cases=cases)


def lab_boundary(folder, initial):
    path = folder/'analog-stderr.log'
    raw = path.read_bytes()
    setup = re.findall(rb'^LAB_TAIL pc=(f836|f851) instruction=(\d+) gate=([0-9a-f]{4}) '
                       rb'io=([0-9a-f]{4}) partial=([0-9a-f]{4}) pending=([0-9a-f]{4}) '
                       rb'cont=([0-9a-f]{4}) pos=([0-9a-f]{4}) state=([0-9a-f]{4})$', raw, re.M)
    if [s[0] for s in setup] != [b'f836', b'f851']:
        raise ValueError('expected one instrumented setup call and follow-up')
    keys = ('gate', 'pa56', 'partial', 'pending', 'cont', 'pos', 'lane_mask')
    points = [dict(zip(keys, (int(w, 16) for w in s[2:])), instruction=int(s[1]), pc=s[0].decode())
              for s in setup]
    entered, confirmed = points
    first, = re.findall(rb'^LAB_TAIL first-open-group instruction=(\d+) gate=([0-9a-f]{4}) '
                        rb'pending=([0-9a-f]{4}) pos=([0-9a-f]{4})$', raw, re.M)
    first_open = dict(instruction=int(first[0]), gate=int(first[1], 16), pending=int(first[2], 16),
                      pos=int(first[3], 16))
    t = load(folder)
    writes = [w for w in t['writes'] if w['address'] == 0x006f]
    followup, = [w for w in writes if w['instruction'] == confirmed['instruction'] and w['pc'] == 0xf852]
    reopen, = [w for w in writes if followup['instruction'] < w['instruction'] < first_open['instruction']
               and w['value'] & 8]
    if not (entered['instruction'] < followup['instruction'] and not followup['value'] & 8
            and first_open['gate'] & 8):
        raise ValueError('ambiguous boundary clock order')
    return dict(log_sha256=sha256(raw).hexdigest(), snapshot_before_setup=entered,
                snapshot_after_setup=confirmed, first_stock_open_group=first_open,
                reopened_by=reopen, dsp_instructions_confirmation_to_reopen=reopen['instruction']-followup['instruction'],
                observed_partial_pending_cont_match_shadow=(initial[1:] == [confirmed[k] for k in keys[2:5]]))


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument('rom', type=Path)
    p.add_argument('transition_report', type=Path)
    p.add_argument('captures', nargs='+', type=Path)
    p.add_argument('--reserve-bits', type=int, default=RESERVE_BITS)
    p.add_argument('--lab-boundary', action='store_true', help='verify observer-patch setup/reopen landmarks')
    args = p.parse_args()
    program = load_image(args.rom).dsp_program_segments()[0]
    marker = json.loads(args.transition_report.read_bytes())
    assessed = assess(marker, reserve_bits=args.reserve_bits, holdout=args.captures, holdout_only=True)
    results = []
    for row in assessed['runs']:
        r = dict(path=row['raw_capture_path'], input_sha256=row['input_sha256'], verdict=row['verdict'])
        if row.get('qualified'):
            groups, tail, _, expected = qualified_input(row)
            r.update(isolate(program, groups, tail, expected))
            if args.lab_boundary:
                r['lab_boundary'] = lab_boundary(Path(r['path']), r['old_deframer_state_0323_to_0326'])
        results.append(r)
    print(json.dumps(dict(rom_sha256=sha256(args.rom.read_bytes()).hexdigest(),
                          transition_report_sha256=sha256(args.transition_report.read_bytes()).hexdigest(),
                          reserve_bits=args.reserve_bits, runs=results,
                          interpretation='Independent original 8304 deframer and 8320 bank publisher. '
                          'One publication attempt per modeled tick. No live setup, new-mode traffic, '
                          'CPU service, native deadline, or resynchronization is assumed.'), indent=2))


if __name__ == '__main__':
    main()
