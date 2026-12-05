from courier_emu.imodem_sync_dte import BYTE_PERIOD, ClockedDte, RX_PENDING, TX_PENDING


def test_irq_status_stays_pending_until_guest_services_each_direction():
    port = ClockedDte()
    assert not port.clock(0)
    port.set_enabled(True, 100)
    port.queue_data(b"\x02\x97")
    assert port.clock(100)
    assert port.status == RX_PENDING | TX_PENDING
    assert port.read_data() == 0x40
    assert port.status == TX_PENDING
    assert port.clock(100 + BYTE_PERIOD)
    assert port.status == RX_PENDING | TX_PENDING
    assert not port.clock(100 + 2 * BYTE_PERIOD)
    assert port.read_data() == 0xE9
    port.write_data(0x01)
    assert port.status == 0
    assert port.take_output() == b"\x80"


def test_idle_and_mode_exit_do_not_carry_stale_data_into_a_new_call():
    port = ClockedDte()
    port.set_enabled(True, 0)
    port.queue_data(b"\x00")
    assert port.clock(0)
    port.set_enabled(False, 1)
    assert not port.status
    assert not port.clock(BYTE_PERIOD)
    port.set_enabled(True, 2 * BYTE_PERIOD)
    assert port.clock(2 * BYTE_PERIOD)
    assert port.read_data() == 0xFF
    assert port.bytes_in == 0
    port.write_data(0xF0)
    port.write_data(0x01)  # no second transmit request
    assert port.take_output() == b"\x0f"
    assert port.bytes_out == 1

def test_programmed_dividers_create_separate_fractional_deadlines():
    port = ClockedDte()
    # One count longer on RX, one count shorter on TX.
    port.write_divider(0x06, 0x3B)
    port.write_divider(0x02, 0x39)
    port.set_enabled(True, 0)
    assert port.clock(0)
    port.read_data()
    port.write_data(0xff)
    assert port.clock(BYTE_PERIOD - 1)
    assert port.status == TX_PENDING
    port.write_data(0xff)
    assert not port.clock(BYTE_PERIOD)
    assert port.clock(BYTE_PERIOD + 2)
    assert port.status == RX_PENDING


def test_long_witness_reports_contiguous_prefix_not_bytes_across_a_gap():
    from tools.probe_imodem_eicon_clear import matches

    witness = bytes(range(256)) * 64
    assert matches(b"\xff" + witness, witness) == {
        "exact": True, "offset": 1, "matching_prefix_octets": len(witness),
    }
    splice = 10_000
    received = witness[:splice] + b"\xff" + witness[splice:]
    assert matches(received, witness) == {
        "exact": False, "offset": -1, "matching_prefix_octets": splice,
    }
    assert matches(b"", witness)["matching_prefix_octets"] == 0


def test_sync_data_is_not_ready_until_firmware_hands_off_from_uart():
    from types import SimpleNamespace
    from courier_emu.imodem_sync_dte import DTE_IRQ, SyncDteMachine, UART_A_IRQ

    machine = object.__new__(SyncDteMachine)
    machine.clocked_dte = ClockedDte()
    machine.pic = SimpleNamespace(master=SimpleNamespace(mask=0))
    assert not machine.synchronous_dte_ready
    machine.clocked_dte.set_enabled(True, 0)
    assert not machine.synchronous_dte_ready
    machine.pic.master.mask = 1 << UART_A_IRQ
    assert machine.synchronous_dte_ready
    machine.pic.master.mask |= 1 << DTE_IRQ
    assert not machine.synchronous_dte_ready
