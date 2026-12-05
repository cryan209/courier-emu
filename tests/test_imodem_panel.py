import json
import os
from pathlib import Path
import threading
import time

import pytest

from courier_emu.gui import Session
from courier_emu.imodem_panel import PanelDecoder, PanelWriter, parse_snapshot
from courier_emu.isdn_console import scripted_pump
from courier_emu.nac import NacImage
from tools.trace_imodem_panel import OverlapPeer, PanelTrace


def test_decodes_bearer_modes_independently_of_instant_level():
    decoder = PanelDecoder()
    lamps, blink = decoder.sample(0x45, 7, 10, 1, True)
    assert lamps == {"NS": True, "AA": True, "B1": False, "B2": True}
    assert blink == {"B1": "fast"}
    lamps, blink = decoder.sample(0x51, 8, 0, 2, True)
    assert blink == {"B2": "slow"}


def test_ns_blink_requires_edges_and_resets_when_line_comes_up():
    d = PanelDecoder()
    assert d.sample(1, 0, 0, 1_000_000, False)[1] == {}
    assert d.sample(0, 0, 0, 6_000_000, False)[1] == {}
    assert d.sample(1, 0, 0, 11_000_000, False)[1] == {"NS": "slow"}
    assert d.sample(1, 0, 0, 20_000_000, False)[1] == {}
    d.sample(0, 0, 0, 21_000_000, False)
    assert d.sample(1, 0, 0, 26_000_000, True)[1] == {}


def test_unmapped_image_and_invalid_snapshot():
    read, write = os.pipe()
    try:
        writer = PanelWriter(write, b"not a mapped firmware")
        writer.announce()
        writer(0xff, None)
        states, blink, status = parse_snapshot(os.read(read, 4096))
        assert set(states.values()) == {None}
        assert blink == {} and status == "unmapped"
        assert parse_snapshot('{"panel":"imodem","status":"mapped","lamps":{"AA":1},"blink":{}}') is None
        assert parse_snapshot('{"panel":"imodem","status":"mapped","lamps":{},"blink":{"B1":"fast"}}') is None
    finally:
        os.close(read)
        os.close(write)


@pytest.fixture
def local_firmware():
    path = Path(__file__).resolve().parents[1] / "Ie030002.nac"
    if not path.is_file():
        pytest.skip("optional local I-Modem image not present")
    from hashlib import sha256
    from courier_emu.imodem_panel import TESTED_IMAGE
    if sha256(path.read_bytes()).hexdigest() != TESTED_IMAGE:
        pytest.skip("optional local I-Modem image is not the mapped build")
    return path


def wait_state(session, predicate, timeout=12):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        state = session.state()
        if predicate(state):
            return state
        assert state["running"], state["log"][-2000:]
        time.sleep(.05)
    pytest.fail(f"Timed out: {session.state()}")


def test_real_nac_gui_worker_reports_lamps_and_blink(tmp_path, local_firmware):
    (tmp_path / local_firmware.name).symlink_to(local_firmware)
    session = Session(tmp_path)
    try:
        session.start(local_firmware.name)
        state = wait_state(session, lambda s: s["panel_status"] == "mapped"
                           and "[command port ready]" in s["log"])
        assert state["lamps"]["CD"] is None
        assert state["lamps"]["B1"] is False
        assert state["lamps"]["B2"] is False
        state = wait_state(session, lambda s: s["lamp_blinks"].get("NS") == "slow")
        assert isinstance(state["lamps"]["AA"], bool)
    finally:
        session.stop()


def test_real_overlap_sends_b1_b2_and_clears_only_b2_first(local_firmware):
    image = NacImage.load(local_firmware)
    read, write = os.pipe()
    records = []

    def drain():
        with os.fdopen(read, "rb") as stream:
            records.extend(json.loads(line) for line in stream)

    reader = threading.Thread(target=drain)
    reader.start()
    peer = OverlapPeer(establish="terminal", activate_at=3_000_000,
                       call_at=20_000_000, call_to="7349195", handset=True)
    peer.transitions = []
    writer = PanelWriter(write, image.data)
    machine = PanelTrace(
        image, with_dsp=True, bri=peer, offhook_at=55_000_000, panel_output=writer,
        dte_framing="stored",  # Match the erased-flash B2 overlap witness.
        serial_pump=scripted_pump(["ATS0=1", "ATA"], after=7_000_000, every=23_000_000),
    )
    try:
        report = machine.run(105_000_000).to_dict()
    finally:
        machine.mailbox.close()
        os.close(write)
        reader.join(timeout=5)
    assert not report["error"]
    on = next(i for i, r in enumerate(records)
              if r["lamps"]["B2"] and r["lamps"]["B1"] and r["blink"] == {"B1": "fast"})
    assert any(not r["lamps"]["B1"] and r["blink"].get("B1") == "fast"
               for r in records[on:])
    assert any(not r["lamps"]["B2"] and r["blink"].get("B1") == "fast"
               for r in records[on:])
