"""Extract the sparse flash update for the USRobotics 561001/561002 modem."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import re
from zipfile import ZipFile

FLASH_SIZE = 0x40000
BLOCK_SIZE = 1024
HEADER = re.compile(
    rb"\[PRODUCT ID: *(\*\*561001)\]\[REV: *([\d.]+)\]"
    rb"\[DATE:(\d{4}/\d{2}/\d{2})\]\[OID:(\*\*561002)\]"
    rb"\[B:(.{4})\]\[M:(.{4})\]", re.DOTALL,
)
HEADER_TRAILER = bytes.fromhex("1a0000000074000000")
HEX_RECORD = re.compile(rb":[0-9A-F]+")


@dataclass(frozen=True)
class Update:
    product: str
    alternate: str
    revision: str
    date: str
    # Byte addresses and data, in the Intel HEX byte order. Gaps are absent
    # from the updater, which is not evidence that they are erased on hardware.
    segments: tuple[tuple[int, bytes], ...]

    def flat_image(self, *, word_swap: bool = False) -> bytes:
        """Lay out the update at flash offsets, using FF placeholders in gaps."""
        image = bytearray(b"\xff" * FLASH_SIZE)
        for start, data in self.segments:
            image[start:start + len(data)] = data
        if word_swap:
            image[::2], image[1::2] = image[1::2], image[::2]
        return bytes(image)


def unpack_hex(data: bytes) -> tuple[tuple[str, str, str, str], bytes]:
    match = HEADER.match(data)
    if match is None:
        raise ValueError("not a 561001/561002 DMF header")
    product, rev, date, alternate, b_size, m_size = match.groups()
    start = match.end() + len(HEADER_TRAILER)
    if data[match.end():start] != HEADER_TRAILER:
        raise ValueError("unexpected 5610 DMF header trailer")
    if any(b_size) or int.from_bytes(m_size, "little") != len(data) - start:
        raise ValueError("unexpected 5610 DMF section length")
    payload = data[start:]
    # The updater stores each 1 KiB block backwards and packs ASCII as b<<1.
    # The archived image has one literal CR at a record boundary; preserve it
    # and require valid CRLF-delimited records after restoring the block order.
    if any(x & 1 and x != 0x0d for x in payload):
        raise ValueError("invalid character packing in 5610 DMF")
    text = bytes(x if x == 0x0d else x >> 1 for x in payload)
    text = b"".join(text[i:i + BLOCK_SIZE][::-1] for i in range(0, len(text), BLOCK_SIZE))
    return (product.decode(), alternate.decode(), rev.decode(), date.decode()), text


def read_records(text: bytes) -> tuple[tuple[int, bytes], ...]:
    segments: list[tuple[int, bytearray]] = []
    base = end = 0
    lines = text.split(b"\r\n")
    if lines[-1]:
        raise ValueError("missing final CRLF in 5610 Intel HEX")
    for index, line in enumerate(lines[:-1], 1):
        try:
            if not HEX_RECORD.fullmatch(line) or len(line) < 11:
                raise ValueError
            record = bytes.fromhex(line[1:].decode("ascii"))
            size, address, kind = record[0], int.from_bytes(record[1:3], "big"), record[3]
            if size != len(record) - 5 or sum(record) & 0xff:
                raise ValueError
        except ValueError as error:
            raise ValueError(f"invalid Intel HEX record {index}") from error
        payload = record[4:-1]
        if kind == 2 and size == 2 and address == 0:
            base = int.from_bytes(payload, "big") << 4
        elif kind == 0 and size:
            start = base + address
            if start < end or address + size > 0x10000 or start + size > FLASH_SIZE:
                raise ValueError(f"overlapping, out-of-order or out-of-range 5610 record {index}")
            if not segments or end != start:
                segments.append((start, bytearray()))
            segments[-1][1].extend(payload)
            end = start + size
        elif kind == 1 and size == address == 0 and index == len(lines) - 1 and segments:
            return tuple((start, bytes(data)) for start, data in segments)
        else:
            raise ValueError(f"unexpected record type or layout at Intel HEX record {index}")
    raise ValueError("missing Intel HEX end record")


def load_package(path: Path) -> Update:
    if path.suffix.lower() == ".dmf":
        data = path.read_bytes()
    else:
        with ZipFile(path) as archive:
            members = [name for name in archive.namelist() if name.lower().endswith(".dmf")]
            if len(members) != 1:
                raise ValueError("expected exactly one DMF in the 5610 updater")
            data = archive.read(members[0])
    identity, text = unpack_hex(data)
    return Update(*identity, read_records(text))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path, help="5610 updater EXE or its DMF")
    parser.add_argument("output", type=Path, help="new flat flash image (FF for unprovided bytes)")
    parser.add_argument("--word-swap", action="store_true", help="swap bytes in each 16-bit word for C52 inspection")
    args = parser.parse_args()
    update = load_package(args.package)
    with args.output.open("xb") as output:
        output.write(update.flat_image(word_swap=args.word_swap))
    print(f"{update.product} / {update.alternate}, firmware {update.revision}, {update.date}")
    for start, data in update.segments:
        print(f"{start:05x}-{start + len(data) - 1:05x}: {len(data)} bytes supplied")


if __name__ == "__main__":
    main()
