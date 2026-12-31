"""Build native Courier ROMs from early DOS SDL and SV20 XMD packages."""
import argparse
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from . import xmd
from .sportster import read_stream

X2_IMAGE = "SV20.XMD"
RESET_PREFIX = bytes.fromhex("fa ba a4 ff b8 00 80 ef ea")
# Start, end after padding removal, and the five padding offsets in the DOS
# loader, not in flash. The first stream is the main flash; a second stream
# follows ten bytes later. The same SDL_7666 stream is in two packages.
DOS_LAYOUTS = {
    "SDL_76AE.EXE": (0x55B0, 0x53498, (0x13FDE, 0x22A45, 0x314B6, 0x3FF25, 0x4E995)),
    "SDL_7666.EXE": (0x5650, 0x53100, (0x1407E, 0x22AE5, 0x31555, 0x3FFC5, 0x4EA35)),
    "SDL_7734.EXE": (0x55C0, 0x54732, (0x13FEE, 0x22A55, 0x314C5, 0x3FF35, 0x4E9A5)),
    "SDL0716.EXE": (0x56F0, 0x5595C, (0x1411E, 0x22B85, 0x315F5, 0x40065, 0x4EAD5)),
}


def extract_dos(loader: bytes, name: str) -> bytes:
    start, end, padding = DOS_LAYOUTS[name]
    data = bytearray(loader)
    for offset, size in reversed(list(zip(padding, (2, 11, 11, 11, 11)))):
        if data[offset:offset + size] != bytes(size):
            raise ValueError(f"{name}: unexpected Courier SDL loader padding")
        del data[offset:offset + size]
    if data[start:start + 7] != bytes.fromhex("02 00 00 02 80 00 7c"):
        raise ValueError(f"{name}: missing Courier SDL stream")
    image, after = read_stream(data, start, entry=bytes.fromhex("80 00 00 00"))
    if after != end or not image[-16:].startswith(RESET_PREFIX):
        raise ValueError(f"{name}: unexpected Courier SDL stream end or reset vector")
    return xmd.programmed(image)


def load_package(package: Path) -> bytes:
    try:
        archive = ZipFile(package)
    except BadZipFile as error:
        loader = package.read_bytes()
        # The PCMCIA updater is already a DOS EXE rather than an archive.
        if len(loader) == 373740 and loader.startswith(b"MZ"):
            return extract_dos(loader, "SDL0716.EXE")
        raise ValueError("expected an SDL archive or the SDL0716 DOS loader") from error
    with archive:
        members = archive.namelist()
        for name in DOS_LAYOUTS:
            if name in members:
                return extract_dos(archive.read(name), name)
        if X2_IMAGE in members:
            data = archive.read(X2_IMAGE)
            if len(data) == xmd.EXPECTED_SIZE:
                image = xmd.decode(data)
                if image[-16:].startswith(RESET_PREFIX):
                    return xmd.programmed(image)
            raise ValueError("invalid Courier SV20 XMD image")
    raise ValueError("no supported Courier SDL member in the archive")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("output", type=Path, help="new ROM file")
    args = parser.parse_args()
    image = load_package(args.package)
    with args.output.open("xb") as output:
        output.write(image)


if __name__ == "__main__":
    main()
