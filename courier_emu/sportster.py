"""Build the Sportster Vi DSVD supervisor ROM from the December 1995 update."""
import argparse
from hashlib import sha256
import math
import struct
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


def read_stream(data: bytearray, pos: int, *, entry: bytes = bytes.fromhex('ffff0000')) -> tuple[bytes, int]:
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
        elif kind == 3 and length == 4 and not offset and payload == entry:
            if data[pos:pos + 5] != bytes.fromhex('00000001ff') or rom[-16] != 0xfa:
                raise ValueError("missing SDL end or reset vector")
            return bytes(rom), pos + 5
        else:
            raise ValueError("unexpected SDL record")
    raise ValueError("truncated SDL stream")


def experimental_dsp_pair(modem: bytes) -> bytes:
    """Keep the modem ROM intact and supply a synthetic Vi voice tone routine."""
    if sha256(modem).hexdigest() != 'd57bc46e1bcd6d4dc8872b97bba2d98ba8fb6b8661440c566b534f0b3f82fac9':
        raise ValueError("expected the 20 MHz Courier 8K-word C5x dump")
    voice = bytearray(modem)
    # At 89BE the Vi accumulates phase, loads it into the upper half of
    # ACC and calls 07B1 with AR1 pointing at FD0E. The original mask code
    # is unknown. Use the high eight phase bits for a signed Q15 sine.
    # SACH * / LACL * / BSAR 8 / ADD #0800 / TBLR * / RET
    struct.pack_into('<7H', voice, 2 * 0x07B1,
                     0x9880, 0x6980, 0xBFE7, 0xBF90, 0x0800, 0xA680, 0xEF00)
    table = [round(32767 * math.sin(math.tau * i / 256)) for i in range(256)]
    struct.pack_into('<256h', voice, 2 * 0x0800, *table)
    return modem + voice


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dsp-pair', action='store_true',
                        help='build an experimental modem/voice pair from the Courier C5x dump')
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    if args.dsp_pair:
        image = experimental_dsp_pair(args.source.read_bytes())
    else:
        with ZipFile(args.source) as archive:
            image, _ = extract(archive.read('SDL.EXE'))
    with args.output.open('xb') as output:
        output.write(image)
