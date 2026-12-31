from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import pytest

from courier_emu import courier_sdl, xmd

PACKAGES = Path(__file__).resolve().parents[1] / "docs" / "usrdl"


@pytest.mark.parametrize(("package", "digest"), [
    ("sdl_44.exe", "29994a938857f8d5c83b4155807f1d2c66c1114c09ce59b4530b0c847c1f98b4"),
    ("sdl_61.exe", "94fdda9593b8fe2aa332d236ddaa997e3ff7e3f82c2cd5f517f5bf2b490cf5e5"),
    ("sdlpallb.zip", "94fdda9593b8fe2aa332d236ddaa997e3ff7e3f82c2cd5f517f5bf2b490cf5e5"),
    ("sdl_intl.exe", "dc11c60d4236713089190371b2e2354c30836bc8792066ed511d864936c90235"),
    ("sdl0716.exe", "4abd03809d2f5b9de154d130c5e77adba99b29f7f566bd3cde21a8f465b315ce"),
    ("crintl72.zip", "ca258f326bd4fe6f73d84bf1f9e357916b3c55b235865112ce6e4dad7fff3b94"),
])
def test_programmed_flash(package, digest):
    image = courier_sdl.load_package(PACKAGES / package)
    assert len(image) == xmd.FLASH_SIZE
    assert xmd.programmed(image) == image
    assert sha256(image).hexdigest() == digest


@pytest.mark.parametrize(("offset", "error"), [
    (0x13FDE, "unexpected Courier SDL loader padding"),
    (0x55BB, "bad SDL record"),
])
def test_uk_rejects_corrupt_loader(offset, error):
    with ZipFile(PACKAGES / "sdl_44.exe") as archive:
        loader = bytearray(archive.read("SDL_76AE.EXE"))
    loader[offset] ^= 1
    with pytest.raises(ValueError, match=error):
        courier_sdl.extract_dos(loader, "SDL_76AE.EXE")
