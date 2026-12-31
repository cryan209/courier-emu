"""Compare courier_pair --trace-speech packets and independently decode both directions."""
import argparse
import array
import math
from pathlib import Path
import struct
import subprocess
import sys
import wave


def packets(path):
    data = path.read_bytes()
    if not data or len(data) % 65:
        raise ValueError(f"{path}: expected complete SSN1/SSB2 packets")
    return [data[i:i + 65] for i in range(0, len(data), 65)]


def truespeech(frames):
    # DSP Group TrueSpeech 8.5. Strip the sequence byte from each pair of frames.
    data = b"".join(packet[1:] for packet in frames)
    fmt = struct.pack("<HHIIHHHHH", 0x22, 1, 8000, 1067, 32, 1, 32, 1, 240) + bytes(28)
    body = (b"WAVEfmt " + struct.pack("<I", len(fmt)) + fmt
            + b"fact" + struct.pack("<II", 4, len(frames) * 480)
            + b"data" + struct.pack("<I", len(data)) + data)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def read_pcm(path):
    with wave.open(str(path)) as wav:
        if wav.getparams()[:3] != (1, 2, 8000):
            raise ValueError(f"{path}: expected mono 8 kHz 16-bit PCM")
        samples = array.array("h", wav.readframes(wav.getnframes()))
    if sys.byteorder != "little":
        samples.byteswap()
    return samples


def write_pcm(path, samples):
    if sys.byteorder != "little":
        samples = samples[:]
        samples.byteswap()
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", "NONE"))
        wav.writeframes(samples.tobytes())


def align(ref, dac, skip=16000):
    # DAC capture begins at CONNECT. Search the first four seconds for
    # decoder startup, first by energy and then at single-sample resolution.
    def energy(samples):
        return [math.sqrt(sum(x*x for x in samples[i:i+80]))
                for i in range(0, len(samples)-79, 80)]

    def cosine(a, b):
        xy = xx = yy = 0
        for x, y in zip(a, b):
            xy += x*y
            xx += x*x
            yy += y*y
        return xy / math.sqrt(xx*yy) if xx and yy else 0

    a, b = energy(ref), energy(dac)
    # Short calls may end less than four seconds after the first word.
    # Use every overlapping frame at each lag, excluding the pickup beep.
    offset = skip // 80
    lag = max(range(401), key=lambda d: cosine(a[offset:], b[offset+d:])) * 80
    n = min(len(a), len(b) - (lag+160)//80) - offset
    if n < 10:
        raise ValueError("insufficient speech to align")
    # Subsample across the whole passage to avoid favouring one loud syllable.
    step = max(1, n*80//5000)
    offset *= 80
    x = ref[offset:offset+n*80:step]
    score, delay = max((cosine(x, dac[offset+d:offset+d+n*80:step]), d)
                       for d in range(max(0, lag-160), lag+161))
    if score < 0.35:
        raise ValueError(f"cannot align independent decode (cosine {score:.3f})")
    return delay


def decoder_bursts(ref, dac):
    """Flag loud DAC windows over 12 dB above the corresponding reference."""
    for i in range(0, len(dac) - 239, 240):
        native = math.sqrt(sum(x*x for x in dac[i:i+240]) / 240)
        other = math.sqrt(sum(x*x for x in ref[i:i+240]) / 240)
        if native > 6000 and native > 4 * other:
            yield i / 8000, native, other


def report_bleed(mic, local, ref, dac, check=False):
    # Compare like-for-like during actual microphone silence. Both taps
    # begin at CONNECT, four seconds before the aligned playback files.
    quiet = count = 0
    decoded = native = 0
    double_talk = 0
    for i in range(0, len(ref) - 159, 160):
        start = i + 32000
        far = mic[start:start+160]
        near = local[start:start+160]
        active = len(near) == 160 and sum(v*v for v in near) >= 160 * 180**2
        if len(far) < 160:
            break
        if any(far):
            if active and sum(v*v for v in far) >= 160 * 180**2:
                double_talk += 160
            quiet = 0
            continue
        quiet += 160
        if quiet < 4160 or not active or (check and double_talk < 4000):
            continue
        count += 160
        decoded += sum(v*v for v in ref[i:i+160])
        native += sum(v*v for v in dac[i:i+160])

    def db(power):
        return 10 * math.log10(power / count / 32768**2) if power else -math.inf

    if count:
        print(f"  local speech, remote mic silent ({count//8} ms): "
              f"FFmpeg {db(decoded):.1f}, DAC {db(native):.1f} dBFS")

    if check:
        if count < 4000:
            print("  insufficient local-only speech following double talk")
            return False
        if db(native) > -75 or db(decoded) > -75:
            print("  residual above -75 dBFS after double talk")
            return False
    return True


def compare(prefix, sender, receiver, check=False):
    def file(side, suffix):
        return Path(f"{prefix}-{side}{suffix}")

    tx = packets(file(sender, "-tx.bin"))
    rx = packets(file(receiver, "-rx.bin"))
    if len(rx) > len(tx) or tx[:len(rx)] != rx:
        raise ValueError(f"{sender}: packet loss, insertion or changed bytes")
    print(f"{sender} to {receiver}: {len(rx)} identical packets, {len(tx)-len(rx)} trailing TX")
    encoded = file(receiver, "-truespeech.wav")
    encoded.write_bytes(truespeech(rx))
    pcm = subprocess.check_output(["ffmpeg", "-v", "error", "-xerror", "-i", str(encoded),
                                   "-f", "s16le", "-"])
    if len(pcm) != len(rx)*960:
        raise ValueError("incorrect decoded duration")
    ref = array.array("h", pcm)
    if sys.byteorder != "little":
        ref.byteswap()
    dac = read_pcm(file(receiver, "-dac.wav"))
    length = len(read_pcm(file(receiver, ".wav")))
    write_pcm(file(receiver, "-decoded.wav"), ref)
    if max(map(abs, ref)) < 16:
        peak = max(map(abs, dac[32000:32000+length]))
        print(f"  independent decode near silence, DAC peak {peak}, no reliable alignment")
        return not check and peak < 6000
    try:
        delay = align(ref, dac)
    except ValueError:
        # A burst in only one decoder can dominate the lag estimate.
        # Bound its weight in the alignment search alone. All outputs,
        # levels and burst checks below use the original samples.
        def bounded(samples):
            return [max(-4096, min(4096, v)) for v in samples]
        delay = align(bounded(ref), bounded(dac))
        print("  used bounded amplitudes for alignment")
    # The normal handset WAV begins 4 seconds after CONNECT.
    start = 32000 - delay
    available = min(len(ref) - start, len(dac) - 32000)
    if start < 0 or available < length - 8:
        raise ValueError("trace too short for handset comparison")
    # Native capture can end partway through the last 1 ms host step.
    length = min(length, available)
    ref = ref[start:start+length]
    dac = dac[32000:32000+length]
    write_pcm(file(receiver, "-reference.wav"), ref)
    write_pcm(file(receiver, "-native.wav"), dac)
    dot = sum(x*y for x, y in zip(ref, dac))
    similarity = dot / max(1, math.sqrt(sum(x*x for x in ref)*sum(y*y for y in dac)))
    print(f"  DAC delay {delay} samples, waveform cosine {similarity:.3f}, "
          f"peaks FFmpeg {max(map(abs, ref))}, DAC {max(map(abs, dac))}")

    isolated = report_bleed(read_pcm(file(sender, "-mic.wav")),
                            read_pcm(file(receiver, "-mic.wav")), ref, dac, check)
    bursts = list(decoder_bursts(ref, dac))
    for t, native, other in bursts:
        print(f"  burst at {t:.3f} s, DAC RMS {native:.0f}, FFmpeg RMS {other:.0f}")
    return isolated and not bursts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefix", help="output prefix given to courier_pair --trace-speech")
    parser.add_argument("--check-isolation", action="store_true",
                        help="require quiet returns after both parties have spoken together")
    args = parser.parse_args()
    print(subprocess.check_output(["ffmpeg", "-version"], text=True).splitlines()[0])
    forward = compare(args.prefix, "caller", "answerer", args.check_isolation)
    reverse = compare(args.prefix, "answerer", "caller", args.check_isolation)
    sys.exit(0 if forward and reverse else 1)
