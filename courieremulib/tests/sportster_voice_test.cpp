// Voice mode of the 56K Voice Sportsters: tones, playing and recording, on the line and on
// the microphone and earpiece, in 4-bit IMA ADPCM. GSM and G.721 by playing what it recorded.
// What it hears on the line and tells, the speakerphone, a telephone in the modem's socket, and the volume buttons.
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
    double line_hz = 0, line_hz2 = 0, microphone_hz = 0;
    long at = 0;
    bool syllables = false; // the speakerphone takes a steady tone for noise
    void run(int ms) {
        while (ms--) {
            int16_t a[8], b[8], got[16];
            for (int i = 0; i < 8; ++i, ++at) {
                a[i] = int16_t(line_hz ? 4000 * std::sin(2 * M_PI * line_hz * double(at) / 8000) : 0);
                if (line_hz2) a[i] = int16_t(a[i] + 4000 * std::sin(2 * M_PI * line_hz2 * double(at) / 8000));
                b[i] = int16_t(microphone_hz ? 4000 * std::sin(2 * M_PI * microphone_hz * double(at) / 8000) : 0);
            }
            for (int i = 0; syllables && i < 8; ++i) {
                const double loud = std::pow(std::sin(M_PI * double(at - 8 + i) / 1600), 2);
                a[i] = int16_t(a[i] * loud), b[i] = int16_t(b[i] * loud);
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
    // The caller sends one tone, or two, and what follows a DLE is what it says of them.
    std::string hears(double hz, double hz2, int on, int off, int times) {
        said.clear();
        for (int i = 0; i < times; ++i) {
            line_hz = hz, line_hz2 = hz2;
            run(on);
            line_hz = line_hz2 = 0;
            run(off);
        }
        std::string told;
        for (size_t i = 0; i + 1 < said.size(); ++i) if (said[i] == 16) told += said[++i];
        return told;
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
        played = earpiece;
    }
    Sound played; // on the earpiece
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
    const int model = courier_rom_model(rom.data(), rom.size());
    CHECK(model == COURIER_MODEL_SPORTSTER_VOICE || model == COURIER_MODEL_SPORTSTER_MESSAGE);
    CHECK(courier_settings_size(model) == COURIER_SETTINGS_SIZE);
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
        b.line_hz = b.microphone_hz = 0;
        CHECK(b.command("AT#VLS=2", "VCON\r\n"));
        b.play(b.tape);
        CHECK(b.command("AT#VLS=3", "VCON\r\n"));
        b.line_hz = 700, b.microphone_hz = 1100;
        // Of half a second in the middle, the tone is at least nine tenths.
        CHECK(b.played.size() > 8000);
        if (b.played.size() <= 8000) continue;
        const Sound middle(b.played.begin() + 3000, b.played.begin() + 7000);
        double all = 0;
        for (int16_t s : middle) all += double(s) * s;
        all = std::sqrt(2 * all / double(middle.size()));
        std::printf("%s: tone %.0f of %.0f\n", format, tone(middle, 1100), all);
        CHECK(tone(middle, 1100) > 1000 && tone(middle, 1100) > 0.9 * all);
    }
    CHECK(b.command("AT#VSM=130,8000", "OK\r\n"));
    b.line_hz = b.microphone_hz = 0;

    // The loudspeaker. 12.1.0 lifts its mute, and the others play on the earpiece.
    CHECK(b.command("AT#VLS=4", "OK\r\n"));
    b.play(1500);
    CHECK(tone(b.speaker, 1500) > 1000 || tone(b.earpiece, 1500) > 1000);

    // A telephone in the socket is on the second codec as well, with a call on the line or not.
    for (bool call : {false, true}) {
        CHECK(b.command("AT#VLS=1", "VCON\r\n"));
        if (call) CHECK(b.command("ATA", "VCON\r\n"));
        CHECK(bool(courier_off_hook(b.m)) == call);
        b.play(1500);
        CHECK(tone(b.earpiece, 1500) > 1000 && tone(b.line, 1500) < 1 && tone(b.speaker, 1500) < 1);
        b.line_hz = 700, b.microphone_hz = 1100;
        heard = b.record();
        CHECK(tone(heard, 1100) > 20 * tone(heard, 700) && tone(heard, 1100) > 1000);
        b.line_hz = b.microphone_hz = 0;
    }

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
    b.line_hz = b.microphone_hz = 0;
    b.run(1000);
    static constexpr double rows[] = {697, 770, 852, 941}, columns[] = {1209, 1336, 1477, 1633};
    for (int i = 0; i < 16; ++i) CHECK(b.hears(rows[i / 4], columns[i % 4], 100, 150, 1) == std::string(1, "123A456B789C*0#D"[i]));
    const std::string data = b.hears(1300, 0, 600, 1500, 3), busy = b.hears(480, 620, 500, 500, 9), fax = b.hears(1100, 0, 500, 3000, 2);
    std::printf("data calling %s, busy %s, fax calling %s\n", data.c_str(), busy.c_str(), fax.c_str());
    CHECK(data.find('e') != data.npos && busy.find('b') != busy.npos && fax.find('c') != fax.npos);
    // A caller who has stopped talking. 10.1.29 never runs its detector for ADPCM.
    CHECK(b.command("ATI3", "OK\r\n"));
    const bool deaf = b.said.find("10.1.29") != b.said.npos;
    CHECK(b.command("AT#VSP=30", "OK\r\n")); // tenths of a second
    for (const char *format : {"AT#VSM=128,8000", "AT#VSM=130,8000"}) {
        CHECK(b.command(format, "OK\r\n"));
        CHECK(b.command("AT#VRX", "CONNECT\r\n"));
        b.syllables = true;
        b.hears(700, 0, 1500, 0, 1);
        const bool told = b.hears(0, 0, 4500, 0, 1).find('q') != std::string::npos;
        b.syllables = false;
        CHECK(told == !(deaf && format[9] == '0'));
        b.said.clear();
        b.send("x");
        b.run(500);
        CHECK(b.said.find("VCON\r\n") != b.said.npos);
    }
    CHECK(b.command("ATH", "OK\r\n"));
    // The speakerphone, each end alone and then both. Nobody hears themselves.
    CHECK(b.command("AT#CLS=8", "OK\r\n")); // ATH ended that
    b.command("AT#VLS=6", "\r\n"); // VCON, but OK from 10.1.29
    b.run(500);
    CHECK(b.said.find("ERROR") == b.said.npos);
    CHECK(b.command("ATA", "VCON\r\n"));
    CHECK(b.command("AT#VGR=128", "OK\r\n")); // 12.1.12 has neither until it is told
    CHECK(b.command("AT#VGT=128", "OK\r\n"));
    b.syllables = true;
    for (int who : {1, 2, 3}) {
        b.line_hz = who & 1 ? 700 : 0, b.microphone_hz = who & 2 ? 1100 : 0;
        b.run(1600);
        b.listen();
        b.run(1600);
        const double far = tone(b.earpiece, 700), near = tone(b.line, 1100);
        std::printf("speakerphone: far %.0f, near %.0f\n", far, near);
        CHECK(who == 3 || (who == 1 ? far > 500 && near < 5 : near > 100 && far < 5));
        CHECK(who != 3 || far > 100 || near > 100);
        CHECK(who == 3 || (tone(b.earpiece, 1100) < 100 && tone(b.line, 700) < 100)); // 10.1.29 lets some by when both talk
        CHECK(tone(b.speaker, 700) < 1 && tone(b.speaker, 1100) < 1);
    }
    b.syllables = false;
    b.line_hz = b.microphone_hz = 0;
    CHECK(b.command("ATH", "OK\r\n"));
    CHECK(b.command("AT#CLS=0", "OK\r\n")); // one codec again
    CHECK(b.command("ATI4", "OK\r\n"));
    CHECK(!courier_off_hook(b.m));
    // The volume buttons, by the sound of dialling. The MessagePlus's have a test of their own.
    if (model == COURIER_MODEL_SPORTSTER_VOICE) {
        double loud[3];
        b.run(1500);
        for (int way : {0, 1, 2}) {
            for (int i = 0; way && i < 40; ++i) {
                courier_set_buttons(b.m, way == 1 ? COURIER_BUTTON_DOWN : COURIER_BUTTON_UP);
                b.run(100);
                courier_set_buttons(b.m, 0);
                b.run(100);
            }
            b.listen();
            CHECK(b.command("ATM1X1DT5551234;", "OK\r\n"));
            double sum = 0;
            for (int16_t s : b.speaker) sum += double(s) * s;
            loud[way] = std::sqrt(sum / double(b.speaker.size() + 1));
            CHECK(b.command("ATH", "OK\r\n"));
            b.run(1000);
        }
        std::printf("dialling at %.0f, %.0f and %.0f\n", loud[0], loud[1], loud[2]);
        CHECK(loud[0] > 200 && loud[1] < loud[0] / 20 && loud[2] > loud[0] / 2);
    }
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
