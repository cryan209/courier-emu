// The Sportster MessagePlus on its own when the caller is a fax machine, or its owner
// collecting messages by tone.
//   sportster_message_calls_test FIRMWARE DSP_ROM fax SPEED | dial
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iterator>
#include <map>
#include <string>
#include <vector>

#include "../tools/exchange.hpp"
#include "courieremulib.h"

using Sound = std::vector<int16_t>;
using Bytes = std::vector<uint8_t>;
static int now = 0, failures = 0;
#define CHECK(x) do { if (!(x)) { std::printf("%7.3f  line %d: %s\n", now / 1000.0, __LINE__, #x); ++failures; } } while (0)

struct Modem {
    courier_t *m = nullptr;
    std::string said, to_send; // to_send is for data, no faster than it takes it
    Sound sent; // to the line
    int16_t out[8]{}, in[8]{}, microphone[8]{};
    void run() {
        if (!to_send.empty() && (courier_lamps(m) & COURIER_LAMP_CS))
            to_send.erase(0, courier_write(m, reinterpret_cast<const uint8_t *>(to_send.data()), std::min<size_t>(to_send.size(), 4)));
        courier_line_write(m, in, 8);
        courier_voice_write(m, microphone, 8);
        courier_run(m, 1000);
        courier_line_read(m, out, 8);
        sent.insert(sent.end(), out, out + 8);
        uint8_t c[256];
        for (size_t n; (n = courier_read(m, c, sizeof c));) said.append(reinterpret_cast<char *>(c), n);
    }
};
static Modem plus, fax; // the MessagePlus and its caller
static Exchange exchange;
static Sound line;      // to the MessagePlus, with no caller
static bool up = false;

static void run(int ms = 1) {
    for (; ms > 0; --ms, ++now) {
        plus.run();
        if (!fax.m) {
            const size_t n = std::min<size_t>(8, line.size());
            std::fill_n(plus.in, 8, int16_t(0));
            std::copy_n(line.begin(), n, plus.in);
            line.erase(line.begin(), line.begin() + long(n));
            continue;
        }
        fax.run();
        const bool off_hook = courier_off_hook(fax.m);
        up = off_hook && courier_off_hook(plus.m);
        courier_set_ring(plus.m, off_hook && !up && exchange.dialed.size() == 7 && now % 6000 < 2000);
        for (int i = 0; i < 8; ++i) {
            const int16_t tone = exchange.step(off_hook, fax.out[i]);
            fax.in[i] = up ? int16_t(plus.out[i] / 4) : exchange.dialed.empty() ? tone : int16_t(0);
            plus.in[i] = up ? int16_t(fax.out[i] / 4) : int16_t(0);
        }
    }
}
static bool wait(Modem &e, const std::string &text, int ms) {
    size_t at;
    for (; (at = e.said.find(text)) == e.said.npos; run()) if (!ms--) {
        std::printf("%7.3f  no %s, but \"%s\"\n", now / 1000.0, text.c_str(), e.said.substr(0, 90).c_str());
        ++failures;
        return false;
    }
    e.said.erase(0, at + text.size());
    return true;
}
static void command(Modem &e, const std::string &text) { run(100); e.said.clear(); courier_write(e.m, reinterpret_cast<const uint8_t *>((text + "\r").data()), text.size() + 1); }
static std::string ask(Modem &e, const std::string &text, int ms = 6000) {
    command(e, text);
    std::string all;
    for (; ms-- && e.said.find("OK\r\n") == e.said.npos;) run();
    all = e.said;
    if (all.find("OK\r\n") == all.npos) { std::printf("%s: %s\n", text.c_str(), all.c_str()); ++failures; }
    return all;
}

static double level(const Sound &s, size_t from, size_t n, double hz) {
    double a = 0, b = 0;
    for (size_t i = 0; i < n; ++i) { const double t = 6.283185307 * hz * double(i) / 8000; a += s[from + i] * std::cos(t); b += s[from + i] * std::sin(t); }
    return 2 * std::hypot(a, b) / double(n);
}
static void tones(Sound &to, double a, double b, int ms, double size = 5000) {
    for (int i = 0; i < ms * 8; ++i) to.push_back(int16_t(size * (std::sin(6.283185307 * a * i / 8000) + (b ? std::sin(6.283185307 * b * i / 8000) : 0))));
}
static void press(const std::string &digits) {
    static constexpr double ROW[] = {697, 770, 852, 941}, COLUMN[] = {1209, 1336, 1477};
    for (char c : digits) {
        const int at = int(std::string("123456789*0#").find(c));
        tones(line, ROW[at / 3], COLUMN[at % 3], 150);
        line.insert(line.end(), 1200, 0);
    }
    run(int(line.size() / 8));
}
static Sound talk(int ms) { // syllables, as a steady tone would end the call
    Sound s(size_t(ms) * 8);
    for (size_t i = 0; i < s.size(); ++i) {
        const double t = double(i) / 8000;
        double v = 0;
        for (int k = 1; k < 20; ++k) v += std::sin(6.2832 * k * (120 + 25 * std::sin(6.2832 * 1.1 * t)) * t) / k;
        s[i] = int16_t(3000 * std::max(0.0, std::sin(6.2832 * 2.3 * t)) * (0.6 + 0.4 * std::sin(6.2832 * 0.7 * t)) * v);
    }
    return s;
}
// What it sent, in tenths of a second: the frequency of a beep, 1 for other sound, 0 for silence.
static std::string heard(const Sound &s) {
    std::string all;
    int last = -1, count = 0;
    auto put = [&] { if (last >= 0 && count) all += (last ? last == 1 ? "sound" : std::to_string(last) : std::string("-")) + "x" + std::to_string(count) + " "; };
    for (size_t at = 0; at + 800 <= s.size(); at += 800) {
        double power = 0;
        for (size_t i = 0; i < 800; ++i) power += double(s[at + i]) * s[at + i];
        const double rms = std::sqrt(power / 800);
        int what = rms < 30 ? 0 : 1;
        if (what) for (int hz : {900, 960, 1000, 1080, 1260, 740}) if (level(s, at, 800, hz) / std::sqrt(2) > 0.85 * rms) what = hz;
        if (what != last) { put(); last = what; count = 0; }
        ++count;
    }
    put();
    return all;
}

static bool ring() {
    for (int i = 0; i < 6 && !courier_off_hook(plus.m); ++i) {
        courier_set_ring(plus.m, 1);
        run(2000);
        courier_set_ring(plus.m, 0);
        for (int k = 0; k < 4000 && !courier_off_hook(plus.m); ++k) run();
    }
    plus.sent.clear();
    return courier_off_hook(plus.m);
}
static bool hung_up(int ms) { for (; ms-- && courier_off_hook(plus.m);) run(); return !courier_off_hook(plus.m); }

static int count(const std::string &in, const std::string &what) {
    int n = 0;
    for (size_t at = 0; (at = in.find(what, at)) != in.npos; at += what.size()) ++n;
    return n;
}
// Press keys and give what it says until `ms` later.
static std::string say(const std::string &keys, int ms) {
    plus.sent.clear();
    press(keys);
    run(ms);
    const std::string s = heard(plus.sent);
    std::printf("%7.3f  %s: %s\n", now / 1000.0, keys.c_str(), s.c_str());
    return s;
}
static void leave_message() {
    CHECK(ring());
    run(5000);
    line = talk(3000);
    run(3000);
    CHECK(hung_up(20000));
    run(2000);
}
static void dial() {
    leave_message();
    leave_message();
    CHECK(ask(plus, "AT+MSR=0").find("002,002,002,002,000,000,001,") != std::string::npos);
    CHECK(ring());
    run(2000); // into the greeting, when it listens for the password
    CHECK(count(say("2718", 4000), "1260x") == 2); // a beep for each new message
    CHECK(count(say("1", 16000), "sound") > 8);    // plays them
    say("2", 2000);                                // ends that
    CHECK(count(say("0", 2000), "1260x") == 1);    // a long beep: none is new
    CHECK(count(say("2", 5000), "sound") > 3);     // plays all
    say("0", 2000);                                // ends that
    CHECK(count(say("*", 3000), "1000x") == 1);    // two seconds of tone
    CHECK(hung_up(5000));
    run(2000);
    CHECK(ask(plus, "AT+MSR=0").find("002,002,002,002,") != std::string::npos);

    CHECK(ring());
    run(2000);
    for (int i = 0; i < 3; ++i) CHECK(say("1111", 2500).find("1260x") == std::string::npos);
    CHECK(hung_up(5000)); // after the third
}

// Class 1: a frame ends with DLE ETX, and a DLE in it is doubled.
static void data(const std::string &d) {
    for (char c : d) fax.to_send.append(c == 0x10 ? 2 : 1, c);
    fax.to_send += "\x10\x03";
}
static std::string receive(int ms) {
    std::string d;
    for (size_t i = 0; ms-- > 0; run())
        while (i + 1 < fax.said.size()) {
            const char c = fax.said[i++];
            if (c == 0x10 && fax.said[i++] == 0x03) { fax.said.erase(0, i); return d; }
            d += c;
        }
    return d;
}
// Frames to the last one, whose control field is returned.
static int frames(bool dialled = false) {
    for (;;) {
        if (!dialled) command(fax, "AT+FRH=3");
        if (!wait(fax, "CONNECT\r\n", dialled ? 60000 : 8000)) return -1;
        dialled = false;
        const std::string f = receive(6000);
        std::printf("%7.3f  from it:", now / 1000.0);
        for (uint8_t c : f) std::printf(" %02x", c);
        std::printf("\n");
        wait(fax, "\r\n", 2000);
        if (f.size() < 3) return -1;
        if (uint8_t(f[1]) & 0x10) return uint8_t(f[2]) & 0xfe;
    }
}
static void frame(const std::string &f) {
    command(fax, "AT+FTH=3");
    if (!wait(fax, "CONNECT\r\n", 8000)) return;
    data(f);
    wait(fax, "OK\r\n", 8000);
}
static void picture(const std::string &speed, const std::string &d) {
    command(fax, "AT+FTS=8");
    wait(fax, "OK\r\n", 3000);
    command(fax, "AT+FTM=" + speed);
    if (!wait(fax, "CONNECT\r\n", 8000)) return;
    data(d);
    wait(fax, "OK\r\n", 60000);
}

static void send_fax(const std::string &speed) {
    static const std::map<std::string, std::pair<int, int>> SPEEDS = {{"96", {0x06, 9600}}, {"145", {0x22, 14400}}, {"48", {0x0a, 4800}}, {"24", {0x02, 2400}}};
    const auto [rate, bps] = SPEEDS.at(speed);
    // A T.4 page of bars and blank lines, the first bit of each byte the lowest.
    std::string bits;
    for (int y = 0; y < 160; ++y) {
        bits += "000000000001";
        if (y % 40 < 8) { bits += "010011011" "00110101"; continue; }
        const bool wide = y % 16 < 8;
        for (int x = 0; x < (wide ? 54 : 108); ++x) bits += wide ? "101010" "0000010111" : "10011" "000101";
    }
    const std::string image = bits;
    for (int i = 0; i < 6; ++i) bits += "000000000001";
    bits.resize((bits.size() + 7) / 8 * 8, '0');
    std::string page(bits.size() / 8, 0);
    for (size_t i = 0; i < bits.size(); ++i) page[i / 8] |= char((bits[i] == '1') << (i % 8));

    ask(fax, "AT+FCLASS=1");
    ask(fax, "AT&H1&R2&I0");
    command(fax, "ATDT5551234");
    if (frames(true) != 0x80) { CHECK(!"DIS"); return; }
    frame(std::string("\xff\x13\x83\x00", 4) + char(rate) + "\x78");
    picture(speed, std::string(size_t(bps / 8 * 3 / 2), 0));
    const int answer = frames();
    CHECK(answer == 0x84); // CFR
    if (answer != 0x84) return;
    for (const char *after : {"\xff\x13\x4f", "\xff\x13\x2f"}) { // MPS, another page, and EOP
        picture(speed == "145" ? "146" : speed, page); // V.17 trains briefly after the first time
        command(fax, "AT+FTS=8");
        wait(fax, "OK\r\n", 3000);
        frame(after);
        CHECK(frames() == 0x8c); // MCF
    }
    frame("\xff\x13\xfb");   // DCN
    command(fax, "ATH");
    wait(fax, "OK\r\n", 3000);
    CHECK(hung_up(20000));
    run(3000);
    // It hears the calling tone only once it records, and keeps those seconds as a message too, marked bad.
    CHECK(ask(plus, "AT+MSR=0").find(",001,000,001,001,001,000") != std::string::npos); // voice, fax
    CHECK(ask(plus, "AT+MSR=2").find("002,001,002,255,000,") != std::string::npos); // a fax of two pages
    // The highest bit is first. After its CONNECT the firmware waits 200 ms before it keeps
    // anything (5:8ffa), so a page lacks its first lines.
    const uint8_t *kept = courier_messages(plus.m, nullptr) + 0x20000;
    std::string all;
    for (size_t i = 0; i < 4 * page.size(); ++i) for (int b = 7; b >= 0; --b) all += char('0' + (kept[i] >> b & 1));
    const size_t lost = size_t(bps) * 24 / 100;
    size_t at = 0;
    for (int i = 1; i <= 2; ++i) {
        at = all.find(image.substr(lost), at);
        CHECK(at != all.npos);
        if (at == all.npos) return;
        size_t more = 0;
        while (more < lost && at > more && all[at - more - 1] == image[lost - more - 1]) ++more;
        std::printf("page %d: %zu of %zu bits, without the first %zu ms\n", i, image.size() - lost + more, image.size(), (lost - more) * 1000 / size_t(bps));
        at += image.size() - lost;
    }
}

static Bytes load(const char *path) {
    std::ifstream f(path, std::ios::binary);
    return {std::istreambuf_iterator<char>(f), {}};
}
int main(int argc, char **argv) {
    if (argc < 4) return 2;
    std::setvbuf(stdout, nullptr, _IOLBF, 0);
    const Bytes rom = load(argv[1]), dsp = load(argv[2]);
    if (rom.empty() || dsp.empty()) { std::printf("cannot read the ROMs\n"); return 2; }
    const bool is_fax = !std::strcmp(argv[3], "fax");
    for (Modem *e : {&plus, &fax}) {
        if (e == &fax && !is_fax) break;
        e->m = courier_new(rom.data(), rom.size(), dsp.data(), dsp.size(), nullptr, 0);
        if (!e->m) { std::printf("not a Sportster MessagePlus's ROMs\n"); return 2; }
        courier_set_line(e->m, 57600, 8, 'N', 1);
        courier_set_signals(e->m, COURIER_DTR | COURIER_RTS);
    }
    exchange.outcome = Exchange::RING;
    run(2000);
    for (const char *c : {"AT&F1", "AT+MCS=1", "AT+MCC", "AT+MCP=2718", "AT+MCD=1", "AT+MCF=1"}) ask(plus, c);
    command(plus, "AT+MVR=0");
    wait(plus, "VCON", 3000);
    run(900);
    const Sound words = talk(2000);
    for (size_t i = 0; i < words.size(); i += 8) { std::copy_n(&words[i], 8, plus.microphone); run(); }
    std::fill_n(plus.microphone, 8, int16_t(0));
    courier_write(plus.m, reinterpret_cast<const uint8_t *>(" "), 1);
    wait(plus, "OK\r\n", 3000);
    run(2500);
    if (is_fax) send_fax(argv[4]); else dial();
    for (Modem *e : {&plus, &fax}) if (e->m) courier_free(e->m);
    std::printf("%s\n", failures ? "FAILED" : "passed");
    return failures != 0;
}
