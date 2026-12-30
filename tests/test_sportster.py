from hashlib import sha256
from pathlib import Path
from unittest import TestCase
from zipfile import ZipFile

from courier_emu.sportster import extract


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
