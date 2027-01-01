// The Sportster MessagePlus as an answering machine: a greeting from the microphone, a call
// that it answers after a power cut and with no computer, and the message then listed,
// played, sent to the computer and erased.
//   sportster_message_test UPDATE_OR_FLASH DSP_ROM
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

#include "courieremulib.h"

static int failures = 0;
#define CHECK(x) do { if (!(x)) { std::printf("line %d: %s\n", __LINE__, #x); ++failures; } } while (0)
using Sound = std::vector<int16_t>;
using Bytes = std::vector<uint8_t>;

static double level(const Sound &s) {
    double sum = 0;
    for (int16_t v : s) sum += double(v) * v;
    return s.empty() ? 0 : std::sqrt(sum / double(s.size()));
}
// Syllables of a buzz. A steady tone would be taken for a dial tone and end the call.
static Sound talk(int ms) {
    Sound s(size_t(ms) * 8);
    unsigned noise = 1;
    for (size_t i = 0; i < s.size(); ++i) {
        const double t = double(i) / 8000, syllable = std::max(0.0, std::sin(6.2832 * 2.3 * t)) * (0.6 + 0.4 * std::sin(6.2832 * 0.7 * t));
        double v = 0;
        for (int k = 1; k < 20; ++k) v += std::sin(6.2832 * k * (120 + 25 * std::sin(6.2832 * 1.1 * t)) * t) / k;
        noise = noise * 1103515245 + 12345;
        s[i] = int16_t(syllable * (3000 * v + double(noise >> 20 & 1023) - 512));
    }
    return s;
}

struct Bench {
    courier_t *m;
    std::string said;
    Sound line, microphone, sent, earpiece;
    void run(int ms) {
        while (ms--) {
            int16_t a[8] = {}, b[8] = {}, got[32];
            take(line, a), take(microphone, b);
            courier_line_write(m, a, 8);
            courier_voice_write(m, b, 8);
            courier_run(m, 1000);
            sent.insert(sent.end(), got, got + courier_line_read(m, got, 32));
            earpiece.insert(earpiece.end(), got, got + courier_voice_read(m, got, 32));
            uint8_t c[256];
            for (size_t n; (n = courier_read(m, c, sizeof c));) said.append(reinterpret_cast<char *>(c), n);
        }
    }
    static void take(Sound &from, int16_t *to) {
        const size_t n = std::min<size_t>(8, from.size());
        std::copy_n(from.begin(), n, to);
        from.erase(from.begin(), from.begin() + long(n));
    }
    void send(const std::string &s) { said.clear(); courier_write(m, reinterpret_cast<const uint8_t *>(s.data()), s.size()); }
    bool wait(const char *want, int ms) {
        for (; ms > 0 && said.find(want) == said.npos; ms -= 10) run(10);
        return said.find(want) != said.npos;
    }
    bool command(const std::string &s, const char *want = "OK\r\n", int ms = 5000) {
        send(s + "\r");
        const bool ok = wait(want, ms) && wait("OK\r\n", ms);
        if (!ok) std::printf("%s: %s\n", s.c_str(), said.c_str());
        run(200);
        return ok;
    }
};

static Bytes load(const char *path) {
    std::ifstream f(path, std::ios::binary);
    return {std::istreambuf_iterator<char>(f), {}};
}

int main(int argc, char **argv) {
    if (argc < 3) return 2;
    const Bytes rom = load(argv[1]), dsp = load(argv[2]);
    CHECK(courier_rom_model(rom.data(), rom.size()) == COURIER_MODEL_SPORTSTER_MESSAGE);
    Bench b{courier_new(rom.data(), rom.size(), dsp.data(), dsp.size(), nullptr, 0), {}, {}, {}, {}, {}};
    if (!b.m) { std::printf("not a Sportster MessagePlus's ROMs\n"); return 2; }
    courier_set_line(b.m, 57600, 8, 'N', 1);
    courier_set_signals(b.m, COURIER_DTR | COURIER_RTS);
    b.run(1500);
    CHECK(b.command("ATS0?", "000")); // as its manual has it, and AT&F leaves it
    CHECK(!(courier_lamps(b.m) & COURIER_LAMP_AA));
    CHECK(b.command("AT&F1"));
    CHECK(b.command("ATS0?", "000"));
    CHECK(b.command("AT+MCS=1"));
    CHECK(b.command("AT+MCC"));
    CHECK(b.command("AT+MCR=3"));
    CHECK(b.command("AT+MCP=2718"));
    b.send("AT+MVR=0\r");
    CHECK(b.wait("VCON", 3000));
    b.run(900); // its beep
    b.microphone = talk(3000);
    b.run(3200);
    b.send(" ");
    CHECK(b.wait("OK\r\n", 3000));
    b.run(1500);
    b.earpiece.clear();
    CHECK(b.command("AT+MVP=0", "OK\r\n", 6000));
    b.run(5000);
    CHECK(level(b.earpiece) > 300);
    CHECK(b.command("AT+MSR=0", "002,000,000,000,000,000,001,000"));
    CHECK(b.command("AT+MCW"));
    b.run(500);

    // The power goes, and there is no computer when it is back.
    uint64_t writes = 0;
    const uint8_t *stored = courier_messages(b.m, &writes);
    CHECK(stored && writes);
    if (!stored) return 1;
    const Bytes messages(stored, stored + COURIER_MESSAGES_SIZE), settings(courier_settings(b.m), courier_settings(b.m) + COURIER_SETTINGS_SIZE);
    courier_free(b.m);
    b.m = courier_new(rom.data(), rom.size(), dsp.data(), dsp.size(), settings.data(), 0);
    CHECK(courier_set_messages(b.m, messages.data(), messages.size()) == 0);
    CHECK(courier_set_messages(b.m, messages.data(), 1) == -1);
    b.run(3000);
    int rings = 0;
    for (; rings < 6 && !courier_off_hook(b.m); ++rings) {
        courier_set_ring(b.m, 1);
        b.run(2000);
        courier_set_ring(b.m, 0);
        for (int i = 0; i < 400 && !courier_off_hook(b.m); ++i) b.run(10);
    }
    CHECK(rings == 3);
    b.sent.clear();
    b.run(7500); // the greeting and a beep
    CHECK(level(b.sent) > 100);
    b.line = talk(6000);
    b.run(6000);
    for (int i = 0; i < 3000 && courier_off_hook(b.m); ++i) b.run(10);
    CHECK(!courier_off_hook(b.m));

    courier_set_line(b.m, 57600, 8, 'N', 1);
    courier_set_signals(b.m, COURIER_DTR | COURIER_RTS);
    b.run(1000);
    CHECK(b.command("AT"));
    CHECK(b.command("AT+MCP?", "2718"));
    CHECK(b.command("AT+MSR=0", "002,001,001,"));
    CHECK(b.command("AT+MSR=1", "001,002,"));
    b.earpiece.clear();
    CHECK(b.command("AT+MVP=1"));
    b.run(15000); // another command would stop it
    CHECK(level(b.earpiece) > 300);
    stored = courier_messages(b.m, nullptr);
    const Bytes page(stored + 0x20000, stored + 0x28000);
    unsigned sum = 0;
    for (uint8_t c : page) sum += c;
    char digits[3];
    std::snprintf(digits, sizeof digits, "%02X", sum & 0xff);
    b.send("AT+MTP=4\r");
    b.run(9000);
    const size_t start = b.said.find(digits);
    CHECK(start != b.said.npos && b.said.size() >= start + 2 + page.size());
    int other = 0; // it marks the message as collected on the way
    for (size_t i = 0; start != b.said.npos && i < page.size() && start + 2 + i < b.said.size(); ++i) other += uint8_t(b.said[start + 2 + i]) != page[i];
    CHECK(other <= 1);
    CHECK(b.command("AT+MEA", "OK\r\n", 8000));
    CHECK(b.command("AT+MSR=0", "002,000,000,000,"));
    CHECK(std::all_of(stored + 0x20000, stored + COURIER_MESSAGES_SIZE, [](uint8_t c) { return c == 0xff; }));
    courier_free(b.m);
    std::printf("%s\n", failures ? "FAILED" : "a greeting, a call answered and its message kept");
    return failures != 0;
}
