"""Test the 86Box call harness without requiring a VM or ROMs."""
from configparser import ConfigParser
from pathlib import Path
import runpy

import pytest


harness = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/86box_call_smoke/run.py"))
heard = harness["heard"]
modem_config = harness["modem_config"]


@pytest.mark.parametrize("card_port,base,irq", [(1, "03f8", "4"), (2, "02f8", "3")])
def test_sportster_replaces_guest_uart(card_port, base, irq):
    peer = 3 - card_port
    firmware = ("sportster", "hst") if card_port == 1 else ("hst", "sportster")
    ports, devices = modem_config(firmware, "number = 5550101", "number = 5550102", True)
    cfg = ConfigParser()
    cfg.read_string(f"[Ports (COM & LPT)]\n{ports}\n{devices}")
    serial = cfg["Ports (COM & LPT)"]
    assert serial[f"serial{card_port}_enabled"] == "0"
    assert f"serial{card_port}_device" not in serial
    assert serial[f"serial{peer}_enabled"] == "1"
    assert serial[f"serial{peer}_device"] == "courier_hst"
    assert cfg["Other peripherals"]["courier_isa_enabled"] == "1"
    assert dict(cfg["US Robotics Internal Modem"]) == {
        "firmware": "sportster_v10", "base": base, "irq": irq, "number": f"555010{card_port}",
    }
    assert dict(cfg[f"USRobotics Courier HST Dual Standard (1991) #{peer}"]) == {
        "firmware": "sup0305", "direct": "1", "number": f"555010{peer}",
    }


def test_only_one_internal_card_per_machine():
    firmware = ("sportster", "sportster")
    with pytest.raises(ValueError, match="use --machines"):
        modem_config(firmware, "number = 5550101", "number = 5550102", False)
    ports, devices = modem_config(firmware, "number = 5550101", "", False)
    assert "serial2_enabled = 0" in ports
    assert devices.count("[US Robotics Internal Modem]") == 1


@pytest.mark.parametrize("firmware,slots", [
    (("pcmcia", "v403"), "a"), (("v403", "pcmcia"), "b"), (("pcmcia", "pcmcia"), "ab"),
])
def test_courier_pcmcia_uses_socket_uart(firmware, slots):
    ports, devices = modem_config(firmware, "number = 5550101", "number = 5550102", False)
    cfg = ConfigParser()
    cfg.read_string(f"[Ports (COM & LPT)]\n{ports}\n{devices}")
    assert cfg["PCMCIA"]["controller"] == "pcic_pd6722"
    for port, socket in enumerate("ab", 1):
        serial = cfg["Ports (COM & LPT)"]
        if socket in slots:
            assert serial[f"serial{port}_enabled"] == "0"
            assert cfg["PCMCIA"][f"socket_{socket}"] == "courier_pcmcia"
            assert dict(cfg[f"USRobotics Courier V.Everything PCMCIA #{port}"]) == {
                "firmware": "sdl0716", "number": f"555010{port}",
            }
        else:
            assert serial[f"serial{port}_enabled"] == "1"
            assert serial[f"serial{port}_device"] == "courier"
            assert f"socket_{socket}" not in cfg["PCMCIA"]


def test_card_setup_error(tmp_path):
    log = tmp_path / "guest.log"
    log.write_bytes(b"\x05")
    assert heard(tmp_path, 0) == b""
    log.write_bytes(b"\x05\x01")
    with pytest.raises(RuntimeError, match="PC Card initialization failed in socket B"):
        heard(tmp_path, 0)


def test_status_tags_in_payload_and_incomplete_record(tmp_path):
    log = tmp_path / "guest.log"
    log.write_bytes(b"\x00\x03\x01\x04\x00\x02\x04")
    assert heard(tmp_path, 0) == b"\x03\x02"
    assert heard(tmp_path, 1) == b"\x04"


@pytest.mark.parametrize("tag,port", [(3, 1), (4, 2)])
def test_overrun_fails_even_when_reading_other_port(tmp_path, tag, port):
    (tmp_path / "guest.log").write_bytes(b"\x00A\x01B" + bytes([tag, 0x63]))
    with pytest.raises(RuntimeError, match=f"COM{port} UART overrun at record 2, LSR=0x63"):
        heard(tmp_path, 2 - port)
