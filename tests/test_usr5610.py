from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import pytest

from courier_emu import usr5610

PACKAGE = Path(__file__).resolve().parents[1] / "docs/usrdl/5610-01-02.A.B_v5.22.66.exe"


@pytest.fixture(scope="module")
def dmf():
    with ZipFile(PACKAGE) as archive:
        return archive.read("5610-01-02.ver-5.22.66.dmf")


def test_extract_sparse_update(tmp_path, dmf):
    identity, text = usr5610.unpack_hex(dmf)
    assert identity == ("**561001", "**561002", "5.22.66", "2003/04/07")
    assert text.count(b"\r\n") == 7429
    assert text.endswith(b":00000001FF\r\n")
    update = usr5610.load_package(PACKAGE)
    assert [(start, len(data)) for start, data in update.segments] == [(0x4000, 0x2000), (0x8000, 0x38000)]
    image = update.flat_image()
    assert len(image) == 0x40000
    assert image[:0x4000] == b"\xff" * 0x4000
    assert image[0x6000:0x8000] == b"\xff" * 0x2000
    assert sha256(image).hexdigest() == "81d9dd5819cdb2d7c07b59c945f13087f8413d57d987131e70197e0beb1f4ac7"
    swapped = update.flat_image(word_swap=True)
    assert swapped[0x4004:0x4008] == bytes.fromhex("be418b89")
    assert b"320C52 Operating System" in swapped
    assert b"U.S. Robotics 56K FAX INT V5.22.66" in swapped
    assert sha256(swapped).hexdigest() == "180241dd0c9bf987668e37c0eef93e461fb1f7fe52f7839261730c230076ea53"
    member = tmp_path / "5610.dmf"
    member.write_bytes(dmf)
    assert usr5610.load_package(member) == update


def test_rejects_wrong_length(dmf):
    with pytest.raises(ValueError, match="section length"):
        usr5610.unpack_hex(dmf[:-1])


def test_rejects_bad_character_packing(dmf):
    with pytest.raises(ValueError, match="invalid character packing"):
        usr5610.unpack_hex(dmf[:100] + b"\x83" + dmf[101:])


def test_rejects_bad_checksum(dmf):
    _, text = usr5610.unpack_hex(dmf)
    changed = text.replace(b":2040000084", b":2040000085", 1)
    assert changed != text
    with pytest.raises(ValueError, match="invalid Intel HEX record 2"):
        usr5610.read_records(changed)


def test_rejects_overlapping_records(dmf):
    _, text = usr5610.unpack_hex(dmf)
    header, record, rest = text.split(b"\r\n", 2)
    with pytest.raises(ValueError, match="overlapping"):
        usr5610.read_records(b"\r\n".join((header, record, record, rest)))