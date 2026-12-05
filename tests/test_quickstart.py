import pytest

from courier_emu.quickstart import demo_replies, main


def test_demo_requires_guest_at_and_model_replies():
    report = {
        "status": "instruction-limit",
        "error": None,
        "serial_a": "\r\nOK\r\n\r\nUSRobotics Courier I-Modem with ISDN/V.34\r\nOK\r\n",
    }
    assert demo_replies(report) == [
        "OK", "USRobotics Courier I-Modem with ISDN/V.34", "OK",
    ]
    with pytest.raises(ValueError, match="expected AT and ATI3"):
        demo_replies({**report, "serial_a": "\r\nERROR\r\nOK\r\n"})
    with pytest.raises(ValueError, match="emulation stopped"):
        demo_replies({**report, "error": "CPU fault"})


def test_missing_firmware_points_to_local_input(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        main([str(tmp_path / "missing.nac")])
    assert exc.value.code == 2
    assert "supply your own I-Modem Ie030002.nac" in capsys.readouterr().err


def test_analogue_image_points_to_flash_boot_guide(tmp_path, capsys):
    image = tmp_path / "main.xmf"
    image.touch()
    with pytest.raises(SystemExit) as exc:
        main([str(image)])
    assert exc.value.code == 2
    assert "docs/3453-flash-boot.md" in capsys.readouterr().err
