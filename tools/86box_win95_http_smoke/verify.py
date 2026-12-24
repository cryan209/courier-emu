#!/usr/bin/env python3
"""Verify the isolated Win95 benchmark's root files in a stopped FAT16 disk."""
import argparse
import hashlib
import re
import struct
from pathlib import Path


def read_outputs(image):
    names = (b"HTTPTESTLOG", b"FILE16  BIN", b"FILE64  BIN")
    def u16(buf, offset):
        return struct.unpack_from("<H", buf, offset)[0]

    def u32(buf, offset):
        return struct.unpack_from("<I", buf, offset)[0]

    with image.open("rb") as f:
        mbr = f.read(512)
        if mbr[510:512] != b"\x55\xaa":
            raise ValueError("not an MBR disk image")
        partitions = [mbr[i:i+16] for i in range(446, 510, 16)]
        partitions = [p for p in partitions if p[4] in (0x04, 0x06, 0x0e)]
        if len(partitions) != 1:
            raise ValueError("expected exactly one FAT16 partition")
        base = u32(partitions[0], 8) * 512
        f.seek(base)
        bp = f.read(512)
        bs, spc = u16(bp, 11), bp[13]
        reserved, fats, roots, fat_sectors = u16(bp, 14), bp[16], u16(bp, 17), u16(bp, 22)
        if bs not in (512, 1024, 2048, 4096) or not all((spc, reserved, fats, roots, fat_sectors)):
            raise ValueError("invalid FAT16 BPB")
        root_start = base + (reserved + fats * fat_sectors) * bs
        data_start = root_start + ((roots * 32 + bs - 1) // bs) * bs
        f.seek(root_start)
        directory = f.read(roots * 32)
        result = {}
        for i in range(0, len(directory), 32):
            e = directory[i:i+32]
            if len(e) < 32 or e[0] == 0:
                break
            if e[0] == 0xe5 or e[11] & 0x18 or e[:11] not in names:
                continue
            size, cluster = u32(e, 28), u16(e, 26)
            # Test outputs are small; reject malformed directory entries.
            if size > 1024 * 1024:
                raise ValueError("unexpected output size")
            out, seen = bytearray(), set()
            while len(out) < size:
                if not 2 <= cluster < 0xfff0 or cluster in seen or cluster * 2 >= fat_sectors * bs:
                    raise ValueError("invalid FAT16 chain")
                seen.add(cluster)
                f.seek(data_start + (cluster - 2) * spc * bs)
                block = f.read(spc * bs)
                if len(block) != spc * bs:
                    raise ValueError("truncated cluster")
                out.extend(block)
                f.seek(base + reserved * bs + cluster * 2)
                cluster = u16(f.read(2), 0)
            result[e[:11]] = bytes(out[:size])
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path, help="stopped test VM's raw MBR/FAT16 disk")
    parser.add_argument("--manual", action="store_true",
                        help="permit older manually dialled benchmark logs")
    args = parser.parse_args()
    outputs = read_outputs(args.image)
    log = outputs.get(b"HTTPTESTLOG", b"")
    print(log.decode("ascii", errors="replace"))
    good = b"BOTH DOWNLOADS COMPLETE" in log
    if not args.manual:
        good &= b"RasDialA result=0x00000000" in log and b"RasHangUpA result=0x00000000" in log
    matches = re.findall(rb"FILE(16|64)\.BIN bytes=0x([0-9A-F]+) elapsed_ms=0x([0-9A-F]+) PASS", log)
    sizes = {}
    for name, n, ms in matches:
        sizes[int(name)] = (int(n, 16), int(ms, 16))
    for n in (16, 64):
        actual = outputs.get(f"FILE{n}  BIN".encode())
        ref = hashlib.shake_256(f"courier-win95-{n}k-v1".encode()).digest(n * 1024)
        exact = actual == ref
        count, ms = sizes.get(n, (0, 0))
        good &= exact and count == n * 1024 and ms > 0
        print(f"{n} KiB: exact={exact}; guest_ms={ms}; "
              f"payload_kbps={count*8/ms if ms else 0:.3f}; "
              f"sha256={hashlib.sha256(actual or b'').hexdigest()}")
    return 0 if good else 1


if __name__ == "__main__":
    raise SystemExit(main())
