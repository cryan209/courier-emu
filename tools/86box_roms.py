#!/usr/bin/env python3
"""Make the Courier's files for 86Box's ROM directory.   86box_roms.py ROMS

They come from the board dumps and update files here, and go in ROMS/modem/courier,
and the Sportsters' in ROMS/modem/sportster. Those of the external ones are USRobotics'
updates, which are not in this repository: they are made if .artifact-archives has them.
"""
from __future__ import annotations

import pathlib
import sys
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from courier_emu import courier_sdl, sportster, xmd  # noqa: E402

UPDATES = "firmware/legacy-usrobotics/"
# The supervisor's version, and a dump, an XMD, or a self-extracting archive with one.
SOURCES = {
    "courier403.bin": ("7.4.16", "dumps/courier-board-21210-capture-403/courier-board.rom"),
    "courier767.bin": ("7.6.7", UPDATES + "SDL1202I/V90XX.XMD"),
    "courier7416.bin": ("7.4.16", UPDATES + "SV_49.XMD"),
    "courier7314.bin": ("7.3.14", "dumps/courier-board-21210-capture-01/courier-board.rom"),
    "courier721.bin": ("7.2.1", UPDATES + "USRSDL.EXE"),
    "courier720.bin": ("7.2.0", UPDATES + "USRSDL-1.EXE"),
    "courier714.bin": ("7.1.4", UPDATES + "USRSDL-2.EXE"),
    "courier654.bin": ("6.5.4", UPDATES + "920sdl/USRSDL.XMD"),
    # For the model with a 25 MHz processor.
    "courier403_25.bin": ("7.4.16", UPDATES + "ID25C403/ID25_403.XMD"),
    "courier7314_25.bin": ("7.3.14", "dumps/courier-2806-25mhz-flash-20260912/courier-board.rom"),
}
PCMCIA = "docs/usrdl/sdl0716.exe"
SPORTSTER = "docs/usrdl/dsvd-sdl.exe"
# What is in the external Sportsters' flash from UPDATE_AT up, or all of it.
EXTERNAL = {
    "fax33600_4_3_179.bin": (0x40000, "sportster-external-20261231/00083907ud.bin"),
    "fax33600_4_11_3.bin": (0x40000, "sportster-external-20261231/00083908ud.bin"),
    "fax33600_5_6_1.bin": (0x40000, "sportster-external-20261231/00083909ud.bin"),
    "fax56k_5_11_2.bin": (0x40000, "sportster-external-20261231/22222222ud.bin"),
    "fax56k_11_1_17.bin": (0x80000, "sportster-external-20261231/04207600ud.bin"),
    "voice56k_10_1_29.bin": (0x80000, "sportster-voice-20261231/x2v.flash"),
    "voice56k_12_1_0.bin": (0x80000, "sportster-voice-20261231/v90v.flash"),
    "message56k_12_1_12.bin": (0x80000, "sportster-messageplus-20261231/message_v12_1_12.flash"),
    "tms320c5x.bin": (0x9A6C, "sportster-external-20261231/sportster-839-dsp-rom.bin"),
}
UPDATE_AT = 0x4004
DSP = "dumps/dsp-onchip-rom-20mhz-8k/c5x-onchip-rom-8k.bin"


def flash(source: pathlib.Path) -> bytes:
    data = source.read_bytes()
    if source.suffix.lower() == ".rom":
        return data
    if source.suffix.lower() == ".exe":
        with zipfile.ZipFile(source) as archive:
            data = archive.read("SV20.XMD")
    if len(data) != xmd.EXPECTED_SIZE:
        raise SystemExit(f"{source} is not an XMD")
    return xmd.programmed(xmd.decode(data))


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    target = pathlib.Path(sys.argv[1]) / "modem"
    images = {}
    for name, (version, source) in SOURCES.items():
        image = flash(ROOT / source)
        if xmd.programmed(image) != image:
            raise SystemExit(f"{name}: the checksums are wrong")
        images[target / "courier" / name] = (image, version)
    pcmcia = courier_sdl.load_package(ROOT / PCMCIA)
    images[target / "courier" / "courier716_pcmcia.bin"] = (pcmcia, "7.1.6 PCMCIA")
    images[target / "courier" / "tms320c5x.bin"] = ((ROOT / DSP).read_bytes(), "signal processor")
    with zipfile.ZipFile(ROOT / SPORTSTER) as archive:
        image, _ = sportster.extract(archive.read("SDL.EXE"))
        images[target / "sportster" / "vi33600.bin"] = (image, "Sportster Vi")
    # No dump of the voice processor's ROM is known: this is the other's, with the one routine
    # it lacks made up. The modem does without the file, but has no handset then.
    voice = sportster.experimental_dsp_pair((ROOT / DSP).read_bytes())[-0x4000:]
    images[target / "sportster" / "vi_voice.bin"] = (voice, "Sportster Vi speech, partly made up")
    for name, (size, source) in EXTERNAL.items():
        if (file := ROOT / ".artifact-archives" / source).exists():
            image = file.read_bytes()
            if len(image) != size:
                image = (b"\xff" * UPDATE_AT + image).ljust(size, b"\xff")
            images[target / "sportster" / name] = (image, "external Sportster")
    for path, (image, description) in images.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.read_bytes() != image:
            raise SystemExit(f"{path} is there and is different: move it away first")
        path.write_bytes(image)
        print(path, description)


if __name__ == "__main__":
    main()
