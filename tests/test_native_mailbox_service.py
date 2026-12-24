"""One native step plus mailbox observation must equal the normal board path."""
from collections import Counter
import random
import struct

import pytest

from courier_emu.bridge import CourierDspBridge, HOST_TAG_CELL, HOST_WORD_CELL
from courier_emu.dsp import NativeC5x


def board():
    # LDP #6; OUT @20,tag; OUT @21,word; B 6000. Genuine DSP writes,
    # including more than one word between board observations.
    code = struct.pack('<7H', 0xbc06, 0x0c20, HOST_TAG_CELL,
                       0x0c21, HOST_WORD_CELL, 0x7980, 0x6000)
    core = NativeC5x.from_program(0x6000, code)
    core.set_pc(0x6000)
    core.set_data(0x320, 0x1234)
    core.set_data(0x321, 0xabcd)
    bridge = CourierDspBridge.__new__(CourierDspBridge)
    bridge.core = core
    bridge.boot_rom_enabled = True
    bridge._native_mailbox_service = True
    bridge._native_mailbox_services = 0
    bridge._dsp_cycle_debt = 0.0
    bridge._dsp_cpi = 1.35
    bridge._dsp_mailbox_writes = 0
    bridge._call_overlay_active = False
    bridge.dsp_originated_messages = 0
    bridge.dsp_originated_tags = Counter()
    return bridge


def ordinary(bridge):
    bridge._run_dsp_cycles()
    bridge._collect_dsp_messages()
    if not bridge._call_overlay_active and bridge.core.call_tdm_active():
        bridge._call_overlay_active = True


def snapshot(bridge):
    return (bridge._dsp_cycle_debt, bridge._dsp_cpi,
            bridge._dsp_mailbox_writes, bridge._call_overlay_active,
            bridge.dsp_originated_messages, bridge.dsp_originated_tags,
            bridge.core.state(), bridge.core.io_port_stats(),
            bridge.core.io_output(HOST_TAG_CELL), bridge.core.io_output(HOST_WORD_CELL))


def test_mailbox_service_matches_board_state_and_preserves_last_word():
    a, b = board(), board()
    try:
        if b.core._service_mailbox_function is None:
            pytest.skip("older prebuilt native library")
        rng = random.Random(42)
        accepted = 0
        for step in range(5000):
            if step in (1300, 3200):
                for board_ in (a, b):
                    board_.core.reset()
                    board_.core.set_pc(0x6000)
                    board_.core.set_data(0x320, 0x1234)
                    board_.core.set_data(0x321, 0xabcd)
                    board_._call_overlay_active = False
            if step == 800:
                for board_ in (a, b):
                    board_.core.set_call_tdm_active(True)
            if step % 17 == 0:
                word = rng.randrange(65536)
                for board_ in (a, b):
                    board_.core.set_data(0x321, word)
            cycles = rng.choice((0.25, 0.5, 1, 7.5, 27, 112.625))
            a._dsp_cycle_debt += cycles
            b._dsp_cycle_debt += cycles
            ordinary(a)
            if b._run_native_mailbox_service():
                accepted += 1
            else:
                ordinary(b)
            assert snapshot(a) == snapshot(b)
        assert accepted > 3000
        assert b._native_mailbox_services == accepted
        assert a.dsp_originated_messages > 1000
        assert len(a.dsp_originated_tags) > 50
    finally:
        a.core.close()
        b.core.close()


def test_mailbox_service_declines_old_library_without_stepping():
    b = board()
    try:
        b.core._service_mailbox_function = None
        b._dsp_cycle_debt = 32
        before = snapshot(b)
        assert not b._run_native_mailbox_service()
        assert snapshot(b) == before
    finally:
        b.core.close()
