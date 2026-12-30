"""LPT1 records from the 86Box serial guest, without requiring a VM or ROMs."""
from pathlib import Path
import runpy

import pytest


heard = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/86box_call_smoke/run.py"))["heard"]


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
