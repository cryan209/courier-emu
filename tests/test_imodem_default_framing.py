import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from courier_emu.imodem_config import (
    CONFIGURATION_PAGES, DTE_FORMAT_OFFSET, PAGE_SIZE, default_nvram,
    load_nvram, page_is_sealed, set_dte_framing,
)

ROOT = Path(__file__).resolve().parents[1]


def test_loading_either_saved_store_preserves_its_serial_format(tmp_path):
    original = set_dte_framing(default_nvram(), 3)
    for name in ("flashnvram.sav", "custom.sav"):
        path = tmp_path / name
        path.write_bytes(original)
        assert load_nvram(path) == original
        assert path.read_bytes() == original


@pytest.mark.parametrize("profile,override,expected", [
    ("temporary", [], "8N1"),
    ("temporary", ["--dte-framing", "stored"], "7E1"),
    ("default-file", [], "8N1"),
    ("legacy-file", [], "8N1"),
    ("legacy-file", ["--dte-framing", "7E1"], "7E1"),
])
def test_isdn_launcher_boots_and_answers_with_selected_format(tmp_path, profile, override, expected):
    image = ROOT / "Ie030002.nac"
    if not image.exists():
        pytest.skip("optional I-Modem firmware unavailable")
    if profile == "temporary":
        flash = ["--no-flash-nvram"]
    else:
        path = tmp_path / ("flashnvram.sav" if profile == "default-file" else "legacy.sav")
        if profile == "legacy-file":
            path.write_bytes(set_dte_framing(default_nvram(), 3))
        flash = ["--flash-nvram", str(path)]
    result = subprocess.run(
        [sys.executable, "-m", "courier_emu", "isdn-run", str(image),
         *flash, "--instructions", "32000000", "--send", "ATI4", *override],
        capture_output=True, text=True, check=True, cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
    )
    report = json.loads(result.stdout)
    assert report["error"] is None
    assert report["dte_framing"] == expected
    text = "PARITY=N  WORDLEN=8" if expected == "8N1" else "PARITY=E  WORDLEN=7"
    assert text in report["serial_a"]
    assert report["serial_a"].endswith("OK\r\n")
    if profile == "temporary":
        assert not (tmp_path / "flashnvram.sav").exists()
    else:
        nvram = path.read_bytes()
        for base in range(0, CONFIGURATION_PAGES * PAGE_SIZE, PAGE_SIZE):
            assert page_is_sealed(nvram[base:base + PAGE_SIZE])
            assert nvram[base + DTE_FORMAT_OFFSET] & 7 == (0 if expected == "8N1" else 3)
