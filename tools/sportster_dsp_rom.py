"""Make the external Sportster's DSP ROM from two of USRobotics' updates.

    python tools/sportster_dsp_rom.py 04207600ud.bin 00083907ud.bin OUTPUT

The 56K model 5676 (04207600) keeps in its flash what the 33600 model 839 has in its
processor's mask ROM: from program address 30h, at flash word 20000h. The vectors before
it come from the copy that the 839 (00083907) puts in RAM, but for the reset vector, which
is the early 3453B's. Up to 0de3h all of it equals the ROM read from a 3453B; the rest has
been checked only by running it, and the real ROM may go on after 4d35h.
"""
import struct
import sys

WORDS = 0x4D36


def words(path):
    data = open(path, "rb").read()
    return struct.unpack(f"<{len(data) // 2}H", data[: len(data) // 2 * 2])


def make(model_5676, model_839):
    vectors = list(model_839[0x1E76A - 0x2002 :][:0x30])
    vectors[:2] = 0x7980, 0x0DD5
    return vectors + list(model_5676[0x20000 - 0x2002 :][: WORDS - 0x30])


if __name__ == "__main__":
    rom = make(words(sys.argv[1]), words(sys.argv[2]))
    if len(rom) != WORDS or rom[0x30] in (0, 0xFFFF):
        sys.exit("not those two updates")
    open(sys.argv[3], "wb").write(struct.pack(f"<{WORDS}H", *rom))
