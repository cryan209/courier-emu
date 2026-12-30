"""Build the Sportster Vi DSVD supervisor ROM from the December 1995 update."""
import argparse
from pathlib import Path
from zipfile import ZipFile

from .xmd import crc16


def extract(loader: bytes) -> tuple[bytes, bytes]:
    # SDL.EXE stores the stream in padded DOS arrays. These file offsets
    # split records, including one split immediately after its length byte.
    data = bytearray(loader)
    for start, size in ((0x44EE5, 11), (0x36475, 11), (0x27A05, 11), (0x18F9E, 2)):
        if data[start:start + size] != bytes(size):
            raise ValueError("unexpected Sportster SDL array padding")
        del data[start:start + size]
    main, end = read_stream(data, 0xA570)
    recovery, _ = read_stream(data, end + 10)
    # The Vi boot routine at RAM 0802 carries one CRC through all banks.
    # The newer Courier downloader instead stores two independent CRCs.
    image = bytearray(main)
    image[0x77FFE:0x78000] = crc16(main[:0x77FFE]).to_bytes(2, 'little')
    return bytes(image), recovery


def read_stream(data: bytearray, pos: int) -> tuple[bytes, int]:
    rom = bytearray(b'\xff' * 0x80000)
    base = None
    while pos < len(data):
        length = data[pos]
        record = data[pos:pos + length + 5]
        if len(record) != length + 5 or sum(record) & 255:
            raise ValueError(f"bad SDL record at {pos:#x}")
        pos += len(record)
        offset = int.from_bytes(record[1:3], 'big')
        kind = record[3]
        payload = record[4:-1]
        if kind == 2 and length == 2 and not offset:
            base = (int.from_bytes(payload, 'big') << 4) - 0x80000
        elif kind == 0 and base is not None and length:
            start = base + offset
            if start < 0 or start + length > len(rom):
                raise ValueError("SDL data outside flash")
            rom[start:start + length] = payload
        elif record == bytes.fromhex('04000003ffff0000fb'):
            if data[pos:pos + 5] != bytes.fromhex('00000001ff') or rom[-16] != 0xfa:
                raise ValueError("missing SDL end or reset vector")
            return bytes(rom), pos + 5
        else:
            raise ValueError("unexpected SDL record")
    raise ValueError("truncated SDL stream")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('package', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    with ZipFile(args.package) as archive:
        main, _ = extract(archive.read('SDL.EXE'))
    with args.output.open('xb') as output:
        output.write(main)
