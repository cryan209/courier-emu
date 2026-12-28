#!/usr/bin/env python3
"""Build 3453 emulator images from captured boards or tested 3453C releases."""
import argparse
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DUMPS = ROOT / "dumps"
B_DSP = (ROOT / ".artifact-archives/d-modem-firmware/usr/courier-3453b-dsp-mask-rom"
         / "rom/3453b-dsp-mask-rom-0000-1fff.bin")
B_DSP_SHA256 = "ae392c66f26af169a72caae8a98a798e2e969bf604c353a26db9ec6e64f3f9d8"

# The early B releases use the B/C loader with a high-memory DSP resident.
B_RELEASES = {
    "7699fbad0e906954b1ec7db315af0c17b758f5f4059ba0357401eadebdde1bd4": "2.1.1",
    "299e3bac171b79e8a5c8283f3a24a7b49fda8a68a8480cc384a7ef1413123f28": "2.2.05",
}
C_RELEASES = {
    "26f1989526c4cfb9233535c2f858d99ccf553e7be80d1396266ad3e13fdc3d1f": "2.3.12",
    "dc18055589c161779463d0698974de1b0f8db9573c149aba3c1a578b7ced39b3": "2.3.15",
    "96b989160fd7ae2ce84dcc756f2e1f95e995d7329c0b650f004b5c228f8d8cc6": "2.3.31",
    "c8d44a1c984a203f6e9a91b14c77382706ea05fc2b860081f986c47b6fa7c41e": "2.3.33",
}


def dump(pattern: str, size: int) -> bytes:
    found = sorted(DUMPS.glob(pattern))
    if not found:
        raise ValueError(f"no {DUMPS / pattern}")
    data = found[-1].read_bytes()
    if len(data) != size:
        raise ValueError(f"{found[-1]}: expected {size:#x} bytes, got {len(data):#x}")
    return data


def flash(board: str, main: bytes) -> bytes:
    boot = dump(f"{board}-*bootmodem-read-*/bootmodem.bin", 0x44000)
    # Leave the settings erased for the library to initialise on first boot.
    return boot[:0x40000] + main + b"\xff" * 0x4000 + boot[0x40000:]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out_dir", type=Path)
    parser.add_argument("--xmf", type=Path, action="append",
                        help="build versioned images instead of the two captures (repeatable; "
                             "3453B experimental: " + ", ".join(B_RELEASES.values()) +
                             "; 3453C: " + ", ".join(C_RELEASES.values()) + ")")
    parser.add_argument("--b-dsp", type=Path, default=B_DSP,
                        help="3453B-specific 16 KiB DSP mask ROM from D-Modem/firmware")
    args = parser.parse_args()
    try:
        images = {}
        if args.xmf:
            for path in args.xmf:
                data = path.read_bytes()
                digest = hashlib.sha256(data).hexdigest()
                if digest in B_RELEASES:
                    images[f"3453b-{B_RELEASES[digest]}.flash"] = flash("3453bc", data)
                elif digest in C_RELEASES:
                    images[f"3453c-{C_RELEASES[digest]}.flash"] = flash("3453c", data)
                else:
                    raise ValueError(f"{path}: not a tested 3453B or 3453C XMF; see --help")
        else:
            for board in ("3453c", "3453bc"):
                data = dump(f"{board}-*firmware-read-*/firmware.bin", 0xb8000)
                images[f"{board}.flash"] = flash(board, data)
        if any(name.startswith("3453b-") for name in images):
            dsp = args.b_dsp.read_bytes()
            if hashlib.sha256(dsp).hexdigest() != B_DSP_SHA256:
                raise ValueError(f"{args.b_dsp}: expected the 3453B DSP mask ROM, not a 403 or C52 ROM")
            images["3453b-dsp.bin"] = dsp
        if not args.xmf or any(name.startswith("3453c-") for name in images):
            images["c52.bin"] = dump("3453c-dsp-mask-rom-read-*/dsp-mask-rom-0000-0fff.bin", 0x2000)
        args.out_dir.mkdir(parents=True, exist_ok=True)
        for name, data in images.items():
            (args.out_dir / name).write_bytes(data)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
