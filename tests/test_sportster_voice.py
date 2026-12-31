from array import array
from random import Random
from unittest import TestCase

from tools.sportster_voice import align, decoder_bursts, report_bleed, truespeech


class VoiceTraceTest(TestCase):
    def test_wav_excludes_sequence_bytes(self):
        payload = bytes(range(64))
        data = truespeech([b'\xff' + payload, b'\x01' + payload])
        self.assertEqual(data[:4], b'RIFF')
        self.assertEqual(int.from_bytes(data[4:8], 'little'), len(data) - 8)
        self.assertEqual(data[20:22], b'\x22\0')
        self.assertEqual(data.split(b'data', 1)[1][4:], payload * 2)

    def test_alignment(self):
        rng = Random(30)
        ref = array('h', (rng.randrange(-3000, 3000) for _ in range(8000)))
        ref[3000:4200] = array('h', [0]) * 1200
        dac = array('h', [0]) * 12703 + ref + array('h', [0]) * 24000
        self.assertEqual(align(ref, dac, skip=0), 12703)

    def test_only_loud_disagreements(self):
        ref = [0] * 240 + [1000] * 240 + [18000] * 240
        dac = [100] * 240 + [20000] * 240 + [22000] * 240
        self.assertEqual(list(decoder_bursts(ref, dac)), [(0.03, 20000, 1000)])

    def test_isolation_requires_prior_double_talk_and_checks_both_taps(self):
        # Four seconds of lead-in, then 500 ms of shared speech. Ignore
        # the first 500 ms after mute so delayed speech can drain.
        near = [0] * 32000 + [600] * 12000
        far = near[:36000] + [0] * 8000
        quiet = [500] * 8000 + [3] * 4000
        leaked = [500] * 8000 + [50] * 4000
        self.assertTrue(report_bleed(far, near, quiet, quiet, check=True))
        self.assertFalse(report_bleed(far, near, quiet, leaked, check=True))
        self.assertFalse(report_bleed(far, near, leaked, quiet, check=True))
        self.assertFalse(report_bleed([0] * len(far), near, quiet, quiet, check=True))
