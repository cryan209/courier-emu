import pytest

from courier_emu.xmd import FLASH_SIZE, HEADER_SIZE, XmdFormatError, XmdImage


def test_sv20_decoded_header_is_not_part_of_flash(tmp_path):
    header = bytes.fromhex('fdba f8b7 92a7 f6f7 0155').ljust(HEADER_SIZE, b'\0')
    flash = b'\xff' * (FLASH_SIZE - 16) + bytes.fromhex('faba a4ff b800 80ef ea21 1a00 fc06 0000')
    path = tmp_path / 'sv20.bin'
    path.write_bytes(header + flash)
    assert XmdImage.load(path).flash == flash
    path.write_bytes(header + bytes(FLASH_SIZE))
    with pytest.raises(XmdFormatError):
        XmdImage.load(path)
