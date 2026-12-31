// Voice mode of the 56K Voice Sportsters: tones, playing and recording, on the line and on
// the microphone and earpiece, in 4-bit IMA ADPCM. GSM and G.721 by playing what it recorded.
//   sportster_voice_test UPDATE_OR_FLASH DSP_ROM
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

#include "courieremulib.h"

static int failures = 0;
#define CHECK(x) do { if (!(x)) { std::printf("line %d: %s\n", __LINE__, #x); ++failures; } } while (0)
using Sound = std::vector<int16_t>;

// How strong a tone is in the last two thirds of it.
static double tone(const Sound &s, double hz) {
    double c = 0, d = 0;
    const size_t from = s.size() / 3, n = s.size() - from;
    for (size_t i = from; i < s.size(); ++i) c += s[i] * std::cos(2 * M_PI * hz * double(i) / 8000), d += s[i] * std::sin(2 * M_PI * hz * double(i) / 8000);
    return n ? 2 * std::hypot(c, d) / double(n) : 0;
}

struct Adpcm {
    int value = 0, index = 0;
    int take(int code) {
        static const std::vector<int> steps = [] {
            std::vector<int> v{7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767};
            return v;
        }();
        static constexpr int moves[] = {-1, -1, -1, -1, 2, 4, 6, 8};
        const int step = steps[size_t(index)];
        const int by = (step >> 3) + (code & 4 ? step : 0) + (code & 2 ? step >> 1 : 0) + (code & 1 ? step >> 2 : 0);
        value = std::clamp(code & 8 ? value - by : value + by, -32768, 32767);
        index = std::clamp(index + moves[code & 7], 0, 88);
        return value;
    }
    int code(int sample) { // the one that comes nearest
        int best = 0, off = 1 << 20;
        for (int c = 0; c < 16; ++c) {
            Adpcm after = *this;
            if (const int d = std::abs(after.take(c) - sample); d < off) best = c, off = d;
        }
        take(best);
        return best;
    }
};

struct Bench {
    courier_t *m;
    std::string said;
    Sound line, earpiece, speaker;
    double line_hz = 0, microphone_hz = 0;
    long at = 0;
    void run(int ms) {
        while (ms--) {
            int16_t a[8], b[8], got[16];
            for (int i = 0; i < 8; ++i, ++at) {
                a[i] = int16_t(line_hz ? 4000 * std::sin(2 * M_PI * line_hz * double(at) / 8000) : 0);
                b[i] = int16_t(microphone_hz ? 4000 * std::sin(2 * M_PI * microphone_hz * double(at) / 8000) : 0);
            }
            courier_line_write(m, a, 8);
            courier_voice_write(m, b, 8);
            courier_run(m, 1000);
            line.insert(line.end(), got, got + courier_line_read(m, got, 16));
            earpiece.insert(earpiece.end(), got, got + courier_voice_read(m, got, 16));
            speaker.insert(speaker.end(), got, got + courier_speaker_read(m, got, 16));
            uint8_t c[64];
            for (size_t n; (n = courier_read(m, c, sizeof c));) said.append(reinterpret_cast<char *>(c), n);
        }
    }
    void send(const std::string &s) { courier_write(m, reinterpret_cast<const uint8_t *>(s.data()), s.size()); }
    bool command(const std::string &s, const char *want) {
        said.clear();
        send(s + "\r");
        for (int i = 0; i < 100 && said.find(want) == said.npos; ++i) run(50);
        const bool ok = said.find(want) != said.npos;
        if (!ok) std::printf("%s: %s\n", s.c_str(), said.c_str());
        return ok;
    }
    void listen() { line.clear(); earpiece.clear(); speaker.clear(); }
    // Play a second of a tone.
    void play(double hz) {
        Adpcm coder;
        std::string data;
        for (int i = 0; i < 8000; i += 2) {
            const int low = coder.code(int(8000 * std::sin(2 * M_PI * hz * i / 8000)));
            const char c = char(low | coder.code(int(8000 * std::sin(2 * M_PI * hz * (i + 1) / 8000))) << 4);
            data += c;
        }
        play(data);
    }
    void play(const std::string &plain) {
        CHECK(command("AT#VTX", "CONNECT\r\n"));
        std::string data;
        for (char c : plain) data.append(c == 16 ? 2 : 1, c); // DLE
        listen();
        for (size_t sent = 0; sent < data.size(); run(1))
            if (courier_status(m) & COURIER_CTS) {
                const std::string some = data.substr(sent, 8);
                send(some);
                sent += some.size();
            }
        said.clear();
        send("\x10\x03");
        for (int i = 0; i < 40 && said.find("VCON\r\n") == said.npos; ++i) run(50);
        CHECK(said.find("VCON\r\n") != said.npos);
    }
    std::string tape; // the bytes of the last recording
    Sound record() {
        CHECK(command("AT#VRX", "CONNECT\r\n"));
        said.erase(0, said.find("CONNECT\r\n") + 9);
        run(1500);
        const std::string data = said;
        Adpcm coder;
        Sound heard;
        tape.clear();
        for (size_t i = 0; i < data.size(); ++i) {
            if (data[i] == 16 && (++i == data.size() || data[i] != 16)) continue; // what it tells
            tape += data[i];
            heard.push_back(int16_t(coder.take(data[i] & 15)));
            heard.push_back(int16_t(coder.take(data[i] >> 4 & 15)));
        }
        said.clear();
        send("x");
        for (int i = 0; i < 40 && said.find("VCON\r\n") == said.npos; ++i) run(50);
        CHECK(said.find("VCON\r\n") != said.npos);
        return heard;
    }
};

static std::vector<uint8_t> load(const char *path) {
    std::ifstream f(path, std::ios::binary);
    return {std::istreambuf_iterator<char>(f), {}};
}

int main(int argc, char **argv) {
    if (argc < 3) return 2;
    const auto rom = load(argv[1]), dsp = load(argv[2]);
    CHECK(courier_rom_model(rom.data(), rom.size()) == COURIER_MODEL_SPORTSTER_VOICE);
    CHECK(courier_settings_size(COURIER_MODEL_SPORTSTER_VOICE) == COURIER_SETTINGS_SIZE);
    Bench b{courier_new(rom.data(), rom.size(), dsp.data(), dsp.size(), nullptr, 0), {}, {}, {}, {}};
    if (!b.m) { std::printf("not a Voice Sportster's ROMs\n"); return 2; }
    courier_set_line(b.m, 115200, 8, 'N', 1);
    courier_set_signals(b.m, COURIER_DTR | COURIER_RTS);
    b.run(1000);
    CHECK(b.command("AT&F1", "OK\r\n"));
    CHECK(b.command("AT#CLS=?", "OK\r\n") && b.said.find("2.0,8") != b.said.npos);
    CHECK(b.command("AT#CLS=8", "OK\r\n"));
    CHECK(b.command("AT#VSM=130,8000", "OK\r\n"));

    // The earpiece and microphone, or a telephone in their place. The line has nothing.
    CHECK(b.command("AT#VLS=2", "VCON\r\n"));
    b.play(1500);
    CHECK(tone(b.earpiece, 1500) > 1000 && tone(b.line, 1500) < 1);
    b.line_hz = 700, b.microphone_hz = 1100;
    CHECK(b.command("AT#VLS=3", "VCON\r\n"));
    Sound heard = b.record();
    CHECK(tone(heard, 1100) > 20 * tone(heard, 700) && tone(heard, 1100) > 1000);
    for (const char *format : {"AT#VSM=128,8000", "AT#VSM=129,8000"}) {
        CHECK(b.command(format, "OK\r\n"));
        b.record();
        CHECK(b.tape.size() > (format[9] == '8' ? 2000u : 5000u)); // 33 bytes in 20 ms, or 80
        b.line_hz = b.microphone_hz = 0; // the loudspeaker has these too
        b.play(b.tape); // there, with #VLS=3
        b.line_hz = 700, b.microphone_hz = 1100;
        // Of half a second in the middle, the tone is at least nine tenths.
        CHECK(b.speaker.size() > 8000);
        if (b.speaker.size() <= 8000) continue;
        const Sound middle(b.speaker.begin() + 3000, b.speaker.begin() + 7000);
        double all = 0;
        for (int16_t s : middle) all += double(s) * s;
        all = std::sqrt(2 * all / double(middle.size()));
        std::printf("%s: tone %.0f of %.0f\n", format, tone(middle, 1100), all);
        CHECK(tone(middle, 1100) > 1000 && tone(middle, 1100) > 0.9 * all);
    }
    CHECK(b.command("AT#VSM=130,8000", "OK\r\n"));
    b.line_hz = b.microphone_hz = 0;

    // The loudspeaker.
    CHECK(b.command("AT#VLS=4", "OK\r\n"));
    b.play(1500);
    CHECK(tone(b.speaker, 1500) > 1000); // 10.1.29 plays on the earpiece too

    // The line, once it is off the hook.
    CHECK(b.command("AT#VLS=0", "OK\r\n"));
    CHECK(b.command("ATX1DT1;", "OK\r\n"));
    b.run(2000);
    CHECK(courier_off_hook(b.m));
    b.play(1500);
    CHECK(tone(b.line, 1500) > 100 && tone(b.earpiece, 1500) < 1);
    b.line_hz = 700, b.microphone_hz = 1100;
    heard = b.record();
    CHECK(tone(heard, 700) > 20 * tone(heard, 1100) && tone(heard, 700) > 1000);
    CHECK(b.command("ATH", "OK\r\n"));
    CHECK(b.command("AT#CLS=0", "OK\r\n")); // one codec again
    CHECK(b.command("ATI4", "OK\r\n"));
    CHECK(!courier_off_hook(b.m));
    // M0 is silence there.
    for (const char *dial : {"ATM1X1DT5551234;", "ATM0X1DT5551234;"}) {
        b.run(1000);
        b.listen();
        CHECK(b.command(dial, "OK\r\n"));
        CHECK(courier_off_hook(b.m));
        int peak = 0;
        for (int16_t s : b.speaker) peak = std::max(peak, std::abs(int(s)));
        CHECK((peak > 500) == (dial[3] == '1'));
        CHECK(b.command("ATH", "OK\r\n"));
    }
    courier_free(b.m);
    std::printf(failures ? "%d failed\n" : "all passed\n", failures);
    return failures != 0;
}
