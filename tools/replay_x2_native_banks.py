#!/usr/bin/env python3
"""Isolated original 403 deframer and six-bank receive-credit load test."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import struct

from courier_emu.dsp import NativeC5x
from courier_emu.images import load_image
from courier_emu.rom_link_errors import OUTPUT_SIGNATURE
from courier_emu.rom_rate_trace import BIT_SIGNATURE
from courier_emu.v120 import crc16
from tools.audit_x2_downstream_transition import load
from tools.imodem_receive_boundary import hdlc_events
from tools.replay_x2_native_drain import RESERVE_BITS, assess
from tools.replay_x2_receive_guard import counterexample_frame


RX_ENTRY = 0x8304
BANK_FIRST = 0x58
BANKS = 6
BANK_MASK = ((1 << BANKS) - 1) << 8
ENTRY = 0x210
RETURN = 0x214
# Old HDLC state only: remaining ones, partial octet, bit count, dispatch.
# The input group and output lane cursor are deliberately not transferred.
DEFRAMER_STATE = (0x0323, 0x0324, 0x0325, 0x0326)
HDLC_CONTINUATIONS = (0x8335, 0x8345, 0x835a)


def configure(core):
    for address, words in ((RX_ENTRY, BIT_SIGNATURE), (0x8320, OUTPUT_SIGNATURE)):
        if tuple(core.program(address+i) for i in range(len(words))) != tuple(words):
            raise ValueError('unrecognized 403 receive routines')
    core.configure_host_mailbox()
    # Native circular-bank setup for AR6: CBSR2/CBER2/CBCR. The fixture
    # installs only a call trampoline, not an alternative deframer.
    core.load_program(struct.pack('<9H', 0xbc00, 0xae1c, 0x58, 0xae1d, 0x5d,
                                  0xae1e, 0xef, 0x7980, 0x207), 0x200)
    core.set_pc(0x200)
    core.step(64)
    # LDP 6; MAR *,AR1; CALL 8304; spin at the return address.
    core.load_program(struct.pack('<6H', 0xbc06, 0x8b89, 0x7a80, RX_ENTRY, 0x7980, RETURN), ENTRY)
    for address, word in ((0x0326, 0x8335), (0x0327, BANK_FIRST), (0x037b, 1)):
        core.set_data(address, word)


def replay(program, groups, *, tail_group, tail_service, gate_closes_after=None,
           groups_per_service=None, initial_state=None, save_state=False):
    """Feed whole groups to native 8304; CPU service is explicitly modeled.

    `withhold` drains only after the entire tail. `credit` services an
    optimistic CPU opportunity before it would submit to occupied banks.
    `periodic` services every N tail groups. None models live IRQ timing.
    """
    if (tail_service not in ('credit', 'withhold', 'periodic') or not 0 <= tail_group <= len(groups)
            or (tail_service == 'periodic' and (not groups_per_service or groups_per_service < 1))):
        raise ValueError('unsupported bank replay schedule')
    with NativeC5x.from_program(*program) as core:
        configure(core)
        # Same receive-enable flag as stock. Other bits are held constant
        # in this isolated component with no codec/training task running.
        core.set_data(0x006f, 0x0ecf)
        if initial_state is not None:
            if (len(initial_state) != len(DEFRAMER_STATE) or initial_state[-1] not in HDLC_CONTINUATIONS
                    or any(not 0 <= w <= 0xffff for w in initial_state)):
                raise ValueError('unrecognized old HDLC continuation')
            for address, word in zip(DEFRAMER_STATE, initial_state):
                core.set_data(address, word)
        cursor, output = 0, []
        full_before_group = peak = tail_service_opportunities = 0
        closed = False

        def receive():
            nonlocal cursor
            for _ in range(BANKS):
                if not core.data_channel_status() & (0x100 << cursor):
                    break
                output.append(core.io_output(BANK_FIRST+cursor))
                core.ack_data_channels(1 << cursor)
                cursor = (cursor+1) % BANKS
            else:
                if core.data_channel_status() & BANK_MASK:
                    raise ValueError('bank did not clear on acknowledgement')
            if core.data_channel_status() & BANK_MASK:
                raise ValueError('nonconsecutive native receive-bank publication')

        for i, group in enumerate(groups):
            if gate_closes_after == i:
                closed = True
                core.set_data(0x006f, 0x08e7)
            if not 1 <= len(group) <= 8 or set(group) - {0, 1}:
                raise ValueError('unsupported native startup group')
            if i >= tail_group and tail_service == 'credit' and core.data_channel_status() & BANK_MASK:
                # Conservatively wait for all six credits before retrying
                # service. 8320 itself will not queue a word it cannot post.
                receive()
                tail_service_opportunities += 1
            full_before_group += (core.data_channel_status() & BANK_MASK) == BANK_MASK
            core.set_data(0x0320, sum(bit << b for b, bit in enumerate(group)))
            core.set_data(0x0322, len(group))
            core.set_pc(ENTRY)
            core.step(256)
            if core.state()['pc'] != RETURN:
                raise ValueError('native deframer failed to return within component budget')
            peak = max(peak, (core.data_channel_status() & BANK_MASK).bit_count())
            if i < tail_group:
                receive()
            elif tail_service == 'periodic' and (i-tail_group+1) % groups_per_service == 0:
                receive()
                tail_service_opportunities += 1
        receive()
        result = dict(words=output, peak_occupied_banks=peak, full_bank_group_attempts=full_before_group,
                      tail_service_opportunities=tail_service_opportunities, gate_closed=closed)
        if save_state:
            result['deframer_state'] = [core.data(a) for a in DEFRAMER_STATE]
        return result


def frames(words):
    data, output = bytearray(), []
    for word in words:
        if word < 0x100:
            data.append(word)
        else:
            if word == 0xff00 and len(data) >= 4 and crc16(data) == 0xf0b8:
                output.append(bytes(data))
            data.clear()
    return output


def summarize(result, expected):
    words = result.pop('words')
    packets = frames(words)
    return dict(result, words_published=len(words), non_octet_words=sorted({w for w in words if w >= 256}),
                exact_ordered_frames=packets == expected,
                crc_valid_frames=len(packets), frame_sha256=[sha256(p).hexdigest() for p in packets])


def tight_control(program, marker):
    """A valid frame with enough final data to exceed six unserviced banks."""
    packet, _, wire = counterexample_frame(marker)
    groups = [wire[i:i+8] for i in range(0, len(wire), 8)]
    tail = len(groups)-24
    result = {mode: summarize(replay(program, groups, tail_group=tail, tail_service=mode), [packet])
              for mode in ('credit', 'withhold')}
    result['periodic'] = [dict(groups_per_service=n, **summarize(replay(program, groups,
        tail_group=tail, tail_service='periodic', groups_per_service=n), [packet]))
        for n in (1, 3, 5, 6, 7, 8)]
    return result


def qualified_input(row):
    folder = Path(row['raw_capture_path'])
    if not row['qualified']:
        raise ValueError(f'{folder}: receive cutoff not qualified')
    capture = load(folder)
    if capture['metadata']['input_sha256'] != row['input_sha256']:
        raise ValueError(f'{folder}: capture hashes changed')
    rx = capture['analog_rx']
    bits = rx['raw_bits'][:row['released_bits']]
    raw = rx['raw_groups']
    ends = [start for start, _ in raw[1:]] + [len(rx['raw_bits'])]
    selected = [(start, end, inst) for (start, inst), end in zip(raw, ends) if start < len(bits)]
    if not selected or selected[-1][1] != len(bits):
        raise ValueError('drain cutoff is not on a retained group boundary')
    groups = [bits[start:end] for start, end, _ in selected]
    tail_start_bit = row['bits_seen_at_confirmation'] - row['held_at_confirmation_bits']
    tail_group = sum(start < tail_start_bit for start, _, _ in selected)
    gate = sum(inst < row['arm_instruction'] for _, _, inst in selected)
    expected = [bytes.fromhex(e['complete_hex']) for e in hdlc_events(bits) if e['crc_valid']]
    return groups, tail_group, gate, expected


def run_capture(program, row):
    folder = Path(row['raw_capture_path'])
    groups, tail_group, gate, expected = qualified_input(row)
    bits = [b for group in groups for b in group]
    before_gate = sum(len(g) for g in groups[:gate])
    expected_before_gate = [bytes.fromhex(e['complete_hex']) for e in hdlc_events(bits[:before_gate]) if e['crc_valid']]
    stock = replay(program, groups, tail_group=len(groups), tail_service='credit', gate_closes_after=gate)
    pre_gate_exact = frames(stock['words']) == expected_before_gate
    paced = replay(program, groups, tail_group=tail_group, tail_service='credit')
    burst = replay(program, groups, tail_group=tail_group, tail_service='withhold')
    missing_words = paced['words'][len(burst['words']):]
    burst_only_omits_final_idle = bool(missing_words and set(missing_words) == {0xff00}
                                      and paced['words'][:len(burst['words'])] == burst['words'])
    aged = replay(program, groups[:tail_group], tail_group=tail_group, tail_service='credit')
    idle_tail = (paced['words'][:len(aged['words'])] == aged['words']
                 and paced['words'][len(aged['words']):] == [0xff00] * (len(groups)-tail_group))
    return dict(raw_capture_path=str(folder), input_sha256=row['input_sha256'], groups=len(groups),
                final_groups_held_until_confirmation=len(groups)-tail_group,
                expected_valid_frames_before_gate=len(expected_before_gate),
                stock_exact_before_gate=pre_gate_exact,
                closed_gate_baseline=summarize(stock, expected),
                credit_aware_component=summarize(paced, expected),
                burst_component=summarize(burst, expected),
                burst_only_omits_final_idle=burst_only_omits_final_idle,
                burst_words_missing=len(missing_words),
                aged_groups_only_component=summarize(aged, expected),
                final_held_groups_only_publish_idle_close_words=idle_tail)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('rom', type=Path)
    parser.add_argument('transition_report', type=Path)
    parser.add_argument('captures', nargs='*', type=Path, help='additional known-input capture directories')
    parser.add_argument('--archived', action='store_true', help='include the transition report captures')
    parser.add_argument('--reserve-bits', type=int, default=RESERVE_BITS,
                        help='replay a configured receive reserve, including deliberate lab stress sizes')
    args = parser.parse_args()
    if not args.archived and not args.captures:
        parser.error('provide --archived or at least one additional capture')
    program = load_image(args.rom).dsp_program_segments()[0]
    baseline = json.loads(args.transition_report.read_bytes())
    marker = list(map(int, baseline['first_shared_groups_bits_lsb_first']))
    evidence = assess(baseline, reserve_bits=args.reserve_bits, holdout=args.captures,
                      holdout_only=not args.archived)
    print(json.dumps(dict(rom=str(args.rom), rom_sha256=sha256(args.rom.read_bytes()).hexdigest(),
                          transition_report_sha256=sha256(args.transition_report.read_bytes()).hexdigest(),
                          reserve_bits=args.reserve_bits,
                          tight_tail_control=tight_control(program, marker),
                          runs=[run_capture(program, row) for row in evidence['runs'] if row.get('qualified')],
                          excluded=[{k: row[k] for k in ('raw_capture_path', 'verdict')}
                                    for row in evidence['runs'] if not row.get('qualified')],
                          interpretation='Separate DSP component only. The receive bank has real native '
                                         'publication checks, while CPU credits are modeled. This does '
                                         'not replay original training, CPU acceptance, or ACK timing.'), indent=2))


if __name__ == '__main__':
    main()
