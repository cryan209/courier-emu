from hashlib import sha256
import struct
from pathlib import Path
from unittest import TestCase
from zipfile import ZipFile

from courier_emu.sportster import experimental_dsp_pair, extract


class SportsterTest(TestCase):
    def setUp(self):
        package = Path(__file__).resolve().parents[1] / 'docs/usrdl/dsvd-sdl.exe'
        with ZipFile(package) as archive:
            self.loader = archive.read('SDL.EXE')

    def test_separate_reset_vectors(self):
        main, recovery = extract(self.loader)
        self.assertEqual(main[-8:-3], bytes.fromhex('ea b7 11 01 fc'))
        self.assertEqual(recovery[-8:-3], bytes.fromhex('ea 77 11 00 c0'))
        self.assertEqual(main[0xfc80:0xfc84], bytes.fromhex('b054ebec'))
        self.assertEqual(sha256(main).hexdigest(),
                         '98cb6e2b900903af7109561e937bd036a8b98ee3e7f382b75cdedba8128eb09a')

    def test_bad_split_record(self):
        damaged = bytearray(self.loader)
        damaged[0x18FA0] ^= 1
        with self.assertRaisesRegex(ValueError, 'bad SDL record'):
            extract(damaged)

    def test_missing_second_stream_end(self):
        with self.assertRaises(ValueError):
            extract(self.loader[:0x4e106])

    def test_voice_tone_lookup(self):
        path = Path(__file__).resolve().parents[1] / 'dumps/dsp-onchip-rom-20mhz-8k/c5x-onchip-rom-8k.bin'
        modem = path.read_bytes()
        pair = experimental_dsp_pair(modem)
        self.assertEqual(len(pair), 0x8000)
        self.assertEqual(pair[:0x4000], modem)
        voice = pair[0x4000:]
        self.assertEqual(voice[:0xf62], modem[:0xf62])
        self.assertEqual(voice[0xf70:0x1000], modem[0xf70:0x1000])
        self.assertEqual(voice[0x1200:], modem[0x1200:])
        self.assertEqual(struct.unpack_from('<256h', voice, 0x1000)[::64], (0, 32767, 0, -32767))
        with self.assertRaises(ValueError):
            experimental_dsp_pair(voice)
