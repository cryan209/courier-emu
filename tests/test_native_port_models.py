"""The native lane port models answer what the Python handlers answer."""
import ctypes
import struct

import pytest

from courier_emu.dsp import ImodemHostIo, ImodemShared, LaneHostIo, NativeC5x


def access(model, direction, port, value=0, now=0, size=1):
    out = ctypes.c_uint16()
    function = ctypes.CFUNCTYPE(
        ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_uint16,
        ctypes.c_int, ctypes.c_uint16, ctypes.c_uint64,
        ctypes.POINTER(ctypes.c_uint16))(model.function)
    served = function(model.context, direction, port, size, value, now,
                      ctypes.byref(out))
    return served, out.value


def core():
    return NativeC5x.from_program(0, b"\x00\x00")


def test_wallclock_catchup_gives_cpu_a_turn_without_discarding_target():
    shared = ImodemShared()
    # A full target must take several CPU turns even without PCM or mailbox
    # events forcing the DSP to yield. Multi-cycle instructions may overshoot
    # a cycle budget; these single-cycle NOPs make the boundary exact.
    dsp = NativeC5x.from_program(0, struct.pack('<20000H', *([0x8b00] * 20000)))
    model = ImodemHostIo(shared, cycles_per_instruction=8.064, read_quantum=32)
    try:
        model.configure(dsp.handle, True, wallclock=True)
        model.set_wall_target(15120)
        for turn, expected in enumerate((4128, 8256, 12384, 15120), 1):
            model.advance_serve(turn * 512, 0)
            assert dsp.state()['cycles'] == expected
            assert shared.dsp_instructions == turn * 512
        # Reaching the wall clock does not step ahead of it.
        model.advance_serve(2560, 0)
        assert dsp.state()['cycles'] == 15120
        assert model.clock_stats() == {
            'peak_lag_cycles': 15120, 'bounded_advances': 3, 'advances': 4,
            'data_posts': 0, 'data_acks': 0, 'data_byte_reads': 0,
            'data_torn_words': 0,
            **{f'bank_{bank}_busy_writes': 0 for bank in range(6)}}
    finally:
        model.close()
        dsp.close()


def test_wallclock_status_access_is_not_an_extra_cpu_scheduling_turn():
    shared = ImodemShared()
    dsp = NativeC5x.from_program(0, struct.pack('<20000H', *([0x8b00] * 20000)))
    model = ImodemHostIo(shared, cycles_per_instruction=8.064, read_quantum=0)
    try:
        model.configure(dsp.handle, True, wallclock=True)
        model.set_wall_target(20000)
        model.advance_serve(512, 0)
        before = dsp.state()['cycles']
        for port in (0x18, 0x1a, 0x18):
            assert access(model, 1, port, now=512)[0] == 1
        assert dsp.state()['cycles'] == before
        # Two retired CPU instructions allow 16 DSP cycles, not 5040.
        assert access(model, 1, 0x18, now=514)[0] == 1
        assert dsp.state()['cycles'] - before == 16
        # The wall target was not shortened; a later CPU turn carries on.
        model.advance_serve(1024, 0)
        assert dsp.state()['cycles'] > before + 16
    finally:
        model.close()
        dsp.close()


def test_data_lane_busy_write_counter_distinguishes_acknowledged_bank():
    shared = ImodemShared()
    words = (0xbf80, 0x1234, 0x885d, 0xbf80, 0x5678, 0x885d)
    dsp = NativeC5x.from_program(0, struct.pack('<6H', *words))
    model = ImodemHostIo(shared, cycles_per_instruction=8.064, read_quantum=32)
    try:
        dsp.configure_host_mailbox()
        model.configure(dsp.handle, True)
        dsp.set_io(0x56, 0)  # bank 5 is not free
        dsp.step(3)
        assert model.clock_stats()['bank_5_busy_writes'] == 1
        assert access(model, 2, 0x1a, 0x20)[0] == 1
        dsp.step(3)
        stats = model.clock_stats()
        assert stats['bank_5_busy_writes'] == 1
        assert stats['data_acks'] == 1
        dsp.reset()
        assert model.clock_stats()['bank_5_busy_writes'] == 0
    finally:
        model.close()
        dsp.close()


@pytest.mark.parametrize('paced', [False, True])
def test_wallclock_holding_word_reads_do_not_run_owed_dsp_between_bytes(paced):
    shared = ImodemShared()
    # Send 1234, pause, then send ABCD. A large wall-clock deficit must not
    # execute the second send as a side effect of reading the first word.
    words = [0xbf80, 0x1234, 0x8858] + [0x8b00] * 6000 + [0xbf80, 0xabcd, 0x8858]
    dsp = NativeC5x.from_program(0, struct.pack(f'<{len(words)}H', *words))
    model = ImodemHostIo(shared, cycles_per_instruction=8.064, read_quantum=32)
    try:
        if paced:
            from courier_emu.poll_state import PollState, native_monotonic_ns
            state = PollState()
            state.live_cpu_ns = native_monotonic_ns()
            model.set_poll_state(state)
        dsp.configure_host_mailbox()
        model.configure(dsp.handle, True, wallclock=True)
        dsp.step(3)
        before = dsp.state()['cycles']
        model.set_wall_target(before + 10000)
        assert access(model, 1, 0x40, now=100)[1] == 0x34
        assert access(model, 1, 0x42, now=102)[1] == 0x12
        assert dsp.state()['cycles'] == before
        # The ordinary native scheduler still advances toward the same target.
        model.advance_serve(512, 0, supervisor_turn=paced)
        model.advance_serve(1024, 0, supervisor_turn=paced)
        assert dsp.io_output(0x58) == 0xabcd
    finally:
        model.close()
        dsp.close()


def test_analog_lanes_read_the_dsp_cells_and_commit_window_bytes():
    window = bytearray(b"\xff" * 8)
    other = bytearray(b"\xff" * 8)
    dsp = core()
    model = LaneHostIo()
    try:
        for index in range(12):
            model.set_lane(index, window if index < 8 else other, index % 8)
        model.configure(dsp.handle, True, command_port=0x18, ack_port=0x1A,
                        lane_first=0x40, banks=6, dsp_first=0x58,
                        dsp_status=0x56)
        # Window stores land in the supervisor's own bytes.
        assert access(model, 2, 0x42, 0x5A)[0] == 1
        assert window[1] == 0x5A
        # Odd lane ports and ports it does not model are declined.
        assert access(model, 2, 0x41, 1)[0] == 0
        assert access(model, 1, 0x20)[0] == 0
        # A command strobe publishes the selected banks and raises their bits.
        dsp.set_io(0x56, 0)
        window[0], window[1] = 0x34, 0x12
        assert access(model, 2, 0x18, 0x01)[0] == 1
        assert dsp.io(0x58) == 0x1234 and dsp.io(0x56) & 1
        # The ack port raises the high half.
        assert access(model, 2, 0x1A, 0x02)[0] == 1
        assert dsp.io(0x56) >> 8 == 0x02
        # Status reads are the inverted bits with the idle pattern on top.
        served, value = access(model, 1, 0x18)
        assert served and value == 0xC0 | (~dsp.io(0x56) & 0x3F)
        served, value = access(model, 1, 0x1A)
        assert served and value == 0xC0 | (~(dsp.io(0x56) >> 8) & 0x3F)
        served, value = access(model, 1, 0x40)
        assert served and value == dsp.io_output(0x58) & 0xFF
        reads, writes, last, seen = model.take_counts()
        assert reads[0x18] == 1 and writes[0x18] == 1 and last[0x1A] == 0x02
        # Not live: the status ports go back to Python.
        model.configure(dsp.handle, False, command_port=0x18, ack_port=0x1A,
                        lane_first=0x40, banks=6, dsp_first=0x58,
                        dsp_status=0x56)
        assert access(model, 1, 0x18)[0] == 0
    finally:
        model.close()
        dsp.close()


def test_imodem_model_shares_state_and_holds_back_for_python():
    shared = ImodemShared()
    dsp = core()
    model = ImodemHostIo(shared, cycles_per_instruction=8.064, read_quantum=32)
    try:
        # Lane stores need no core, and live in the shared bytes.
        assert access(model, 2, 0x44, 0xAB)[0] == 1
        assert shared.lanes[0x44] == 0xAB and shared.lane_writes == 1
        assert access(model, 2, 0x58, 1)[0] == 0
        assert access(model, 1, 0x18)[0] == 0          # no live core yet
        model.configure(dsp.handle, True)
        shared.dsp_instructions = 100
        dsp.set_io(0x56, 0)
        # A read inside the quantum answers without running the C5x.
        served, value = access(model, 1, 0x18, now=110)
        assert served and value == 0xC0 | 0x3F
        assert shared.dsp_instructions == 100
        # The loader's reset request is Python's.
        assert access(model, 2, 0x18, 0xFF, now=110)[0] == 0
        # A latch write publishes lane words into the DSP's cells.
        shared.lanes[0x40], shared.lanes[0x42] = 0x21, 0x43
        assert access(model, 2, 0x18, 0x01, now=110)[0] == 1
        assert dsp.io(0x58) == 0x4321 and dsp.io(0x56) & 1
        assert shared.latch_writes == 1
        # Work the harness owes stops further native service until it is done.
        shared.needs_service = 1
        assert access(model, 1, 0x18, now=500)[0] == 0
        shared.needs_service = 0
        assert access(model, 1, 0x18, now=110)[0] == 1
        reads, writes = model.take_counts()
        assert reads[0x18] == 2 and writes[0x44] == 1 and writes[0x18] == 1
    finally:
        model.close()
        dsp.close()


def test_imodem_model_serves_the_host_port_status_and_strobes():
    shared = ImodemShared()
    dsp = core()
    model = ImodemHostIo(shared, cycles_per_instruction=8.064, read_quantum=32)
    try:
        model.configure(dsp.handle, True)
        shared.dsp_instructions = 100
        shared.tx_ready = 0
        dsp.set_io(0x57, 0)
        # 0x1c reads the mailbox status word: transmit-ready, reply-present.
        served, value = access(model, 1, 0x1C, now=110)
        assert served and value == 1 and shared.tx_ready == 1
        shared.rx_present = 1
        assert access(model, 1, 0x1C, now=110) == (1, 3)
        # A reply the harness has yet to offer is its to deal with.
        shared.rx_present = 0
        dsp.set_io(0x57, 0)
        dsp.set_io(0x5F, 0x1234)
        # Writes to 0x1c that commit or acknowledge are declined; others no-ops.
        assert access(model, 2, 0x1C, 0x00, now=110)[0] == 1
        assert access(model, 2, 0x1C, 0x01, now=110)[0] == 0
        assert access(model, 2, 0x1C, 0x02, now=110)[0] == 0
        # 0x1e: strobes publish the window's words and raise the status bits.
        shared.lanes[0x40], shared.lanes[0x42] = 0x21, 0x43
        shared.lanes[0x48], shared.lanes[0x4A] = 0x65, 0x87
        assert access(model, 2, 0x1E, 0x01, now=110)[0] == 1
        assert dsp.io(0x58) == 0x4321 and dsp.io(0x57) == 0x0100
        assert access(model, 2, 0x1E, 0x02, now=110)[0] == 1
        assert dsp.io(0x5A) == 0x8765 and dsp.io(0x57) == 0x0300
        served, value = access(model, 1, 0x1E, now=110)
        assert served and value == (~0x03 & 7)
        # The log the harness replays: writes (8|value) and reads, in order.
        assert list(shared.ov_log[:shared.ov_len]) == [8 | 1, 8 | 2, 4]
        reads, writes = model.take_counts()
        assert reads[0x1C] == 2 and reads[0x1E] == 1
        assert writes[0x1C] == 1 and writes[0x1E] == 2
        # Not live: Python's.
        model.configure(dsp.handle, False)
        assert access(model, 1, 0x1E, now=110)[0] == 0
    finally:
        model.close()
        dsp.close()


def test_analog_model_serves_the_mailbox_status_ports_from_the_latch():
    dsp = core()
    model = LaneHostIo()
    try:
        model.configure(dsp.handle, False, command_port=0x18, ack_port=0x1A,
                        lane_first=0x40, banks=6, dsp_first=0x58,
                        dsp_status=0x56)
        # Until the harness says the runtime protocol is up, they are Python's.
        assert access(model, 1, 0x1C)[0] == 0
        assert access(model, 1, 0x1E)[0] == 0
        model.configure_mailbox(runtime=True, pending=False, inbound=False,
                                overlay=True, overlay_status=0x07,
                                zero_ok=True, status_cell=0x57)
        # Room for a host word unless the DSP has one pending; bit 1 when the
        # DSP's send-complete flag (inverted in the latch) is up, and bit 2
        # the same for a word from the stream sender.
        dsp.set_io(0x57, 0x0006)
        assert access(model, 1, 0x1C) == (1, 1)
        dsp.set_io(0x57, 0x0001)
        assert access(model, 1, 0x1C) == (1, 6)
        dsp.set_io(0x57, 0x0004)
        assert access(model, 1, 0x1C) == (1, 3)
        dsp.set_io(0x57, 0x0002)
        assert access(model, 1, 0x1C) == (1, 5)
        model.configure_mailbox(runtime=True, pending=True, inbound=True,
                                overlay=False, overlay_status=0x07,
                                zero_ok=True, status_cell=0x57)
        dsp.set_io(0x57, 0x0006)
        assert access(model, 1, 0x1C) == (1, 2)
        assert access(model, 1, 0x1E)[0] == 0
        # Writes that do nothing are served; commits and strobes are not.
        assert access(model, 2, 0x1C, 0)[0] == 1
        assert access(model, 2, 0x1C, 2)[0] == 0
        assert access(model, 2, 0x1E, 0)[0] == 1
        assert access(model, 2, 0x1E, 4)[0] == 0
        reads, writes, last, seen = model.take_counts()
        assert reads[0x1C] == 5 and writes[0x1C] == 1 and writes[0x1E] == 1
        assert seen[0x1C] == 1 and last[0x1C] == 0
    finally:
        model.close()
        dsp.close()


def test_native_pic_ports_match_the_python_controllers():
    import random

    from courier_emu.pic import PORTS, InterruptControllers
    from courier_emu.poll_state import PollState

    rng = random.Random(3)
    for trial in range(40):
        state = PollState()
        native = InterruptControllers()
        native.bind(state)
        python = InterruptControllers()
        shared = ImodemShared()
        model = ImodemHostIo(shared, cycles_per_instruction=8.0, read_quantum=32)
        model.set_poll_state(state)
        try:
            for _ in range(200):
                port = rng.choice(PORTS)
                action = rng.choice(("write", "write", "read", "raise"))
                if action == "raise":
                    irq = rng.randrange(16)
                    native.raise_irq(irq)
                    python.raise_irq(irq)
                elif action == "write":
                    value = rng.choice((0x11, 0x20, 0x28, 0x04, 0x02, 0x01, 0x0A, 0x0B,
                                        0x20, 0x60, 0x62, 0xFF, 0x00, rng.randrange(256)))
                    assert access(model, 2, port, value)[0] == 1
                    python.write(port, value)
                else:
                    served, value = access(model, 1, port)
                    assert served and value == python.read(port)
                assert (native.master.irr, native.master.isr, native.master.mask,
                        native.master.vector_base, native.master.init_words) == (
                    python.master.irr, python.master.isr, python.master.mask,
                    python.master.vector_base, python.master.init_words)
                assert (native.slave.irr, native.slave.isr, native.slave.mask,
                        native.slave.vector_base) == (
                    python.slave.irr, python.slave.isr, python.slave.mask,
                    python.slave.vector_base)
        finally:
            model.close()


def test_rom_build_stream_word_reaches_the_cpu_window():
    # The stream sender's `out *, 0060` (DSP 3.1.2 at 0x849e) is what the CPU
    # reads back through 0x60/0x62, which bridge.py serves from io_output.
    words = (0xAE7D, 0x1234, 0x0C7D, 0x0060)  # splk #1234, @7d / out @7d, 0060
    with NativeC5x.from_program(0x8000, b"".join(w.to_bytes(2, "little") for w in words)) as dsp:
        dsp.configure_rom_codec()
        dsp.set_pc(0x8000)
        dsp.step(2)
        assert dsp.io_output(0x60) == 0x1234


def test_timer_expiries_count_tout_pulses_at_the_prd_rate():
    # splk #99, PRD (@25) / splk #20, TCR (TRB reloads TIM) / b $ - TIM
    # reaches zero every 100 cycles with TDDR 0, TINT masked or not: IRQ13 on
    # the I-modem follows these pulses.
    words = (0xAE25, 99, 0xAE26, 0x0020, 0x7980, 0x0004)
    with NativeC5x.from_program(0, struct.pack('<6H', *words)) as dsp:
        dsp.step(2)
        before = dsp.timer_expiries()
        dsp.step_cycles(100_000)
        assert dsp.register(0x25) == 99
        # SPRU056D 9.3.2: TINT rate = CLKOUT / ((TDDR+1) * (PRD+1)).
        assert abs(dsp.timer_expiries() - before - 1000) <= 1


def test_combined_pending_lane_events_and_errors():
    dsp = NativeC5x.from_program(0x638, struct.pack('<5000H', *([0x8b00] * 5000)))
    model = LaneHostIo()
    try:
        if model.has_pending is None:
            pytest.skip("prebuilt library has no combined poll")
        def check(expected):
            assert bool(model.has_pending()) == expected
            assert bool(model.boot_pending() or model.overlay_pending()) == expected
            if model.snapshot is not None:
                assert model.snapshot(dsp.handle) == (int(expected) << 16) | dsp.pc()
            if model.snapshot_xf is not None:
                packed, count, generation = model.snapshot_xf(dsp.handle)
                assert packed == (int(expected) << 16) | dsp.pc()
                assert (count, generation) == dsp.xf_frame_state()
        model.configure(dsp.handle, False, command_port=0x18, ack_port=0x1a,
                        lane_first=0x40, banks=6, dsp_first=0x58, dsp_status=0x56)
        check(False)
        model.configure_boot({1: bytearray(8)}, [], first=1, checksum=None)
        model.set_boot_state(strobes=True, stores=False, remaining=16)
        dsp.set_pc(0x638)
        assert access(model, 2, 0x18, 1)[0] == 1
        check(True)
        # A NOP-only DSP cannot acknowledge the bootstrap strobe.
        events, error = model.take_boot()
        assert len(events) == 1 and events[0][1] and error
        check(False)
        model.set_overlay_window(bytearray(8), first=1, start=4, strobes=(1, 2))
        model.set_overlay_strobes(True)
        assert access(model, 2, 0x1e, 1)[0] == 1
        check(True)
        events, _, error = model.take_overlay()
        assert len(events) == 1 and events[0][0] == 1 and not error
        check(False)
        assert access(model, 2, 0x1e, 2)[0] == 1
        check(True)
        events, _, error = model.take_overlay()
        assert len(events) == 1 and events[0][1] is None and error
        check(False)
    finally:
        model.close()
        dsp.close()


def test_lane_snapshot_uses_current_core_not_previously_configured_core():
    from courier_emu.bridge import CourierDspBridge
    dsp, replacement = core(), core()
    model = LaneHostIo()
    try:
        if model.snapshot is None:
            pytest.skip("older prebuilt library")
        model.configure(dsp.handle, True, command_port=0x18, ack_port=0x1a,
                        lane_first=0x40, banks=6, dsp_first=0x58, dsp_status=0x56)
        dsp.set_pc(0x638)
        assert model.snapshot(None) == 0x20000
        bridge = CourierDspBridge.__new__(CourierDspBridge)
        bridge.core = replacement
        bridge.boot_rom_enabled = bridge.active = bridge.launched = True
        for pc in (0, 0x637, 0x638, 0x652, 0x653, 0x8000, 0xffff):
            replacement.set_pc(pc)
            for started in (False, True):
                bridge._loader_started = started
                snap = model.snapshot(replacement.handle)
                assert snap == pc
                assert bridge._lanes_live(snap) == bridge._lanes_live()
        assert model.snapshot(dsp.handle) == 0x638
    finally:
        model.close()
        dsp.close()
        replacement.close()
