// The 1991 Courier HST through the library's interface: commands at every speed and
// format, settings that AT&W saves and a new modem starts with, the switches, and leaving
// and ending a call.
//   hst_test ROM DSP_ROM
#include <algorithm>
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

static std::vector<uint8_t> load(const char *path) {
    std::ifstream f(path, std::ios::binary);
    return {(std::istreambuf_iterator<char>(f)), {}};
}
static std::string read(courier_t *m) {
    std::string text;
    uint8_t b[64];
    for (size_t n; (n = courier_read(m, b, sizeof b));) text.append(reinterpret_cast<char *>(b), n);
    return text;
}
static bool has(const std::string &text, const char *what) { return text.find(what) != std::string::npos; }
static std::string run(courier_t *m, int limit, bool result) {
    std::string text;
    for (int ms = 0; ms < limit; ++ms) {
        courier_run(m, 1000);
        const std::string more = read(m);
        if (!more.empty()) { text += more; ms = 0; }
        if (result && (has(text, "\nOK\r\n") || has(text, "\nERROR\r\n") || has(text, "\n0\r"))) break;
    }
    return text;
}
static void say(courier_t *m, const std::string &s) { courier_write(m, reinterpret_cast<const uint8_t *>(s.data()), s.size()); }
static std::string command(courier_t *m, const std::string &s) {
    say(m, s + "\r");
    const std::string reply = run(m, 3000, true);
    run(m, 200, false);
    return reply;
}

// Two of them on one line, for so many milliseconds or until both have said something.
struct Pair {
    courier_t *m[2];
    std::string text[2];
    bool pass(int limit, const char *first = nullptr, const char *second = nullptr) {
        text[0].clear(); text[1].clear();
        for (int ms = 0; ms < limit; ++ms) {
            int16_t out[2][8] = {};
            for (int i = 0; i < 2; ++i) { courier_run(m[i], 1000); courier_line_read(m[i], out[i], 8); text[i] += read(m[i]); }
            for (int i = 0; i < 2; ++i) for (int16_t &s : out[i]) s = int16_t(s / 3);
            for (int i = 0; i < 2; ++i) courier_line_write(m[i], out[1 - i], 8);
            if ((first || second) && (!first || has(text[0], first)) && (!second || has(text[1], second))) return true;
        }
        return !first && !second;
    }
};

int main(int argc, char **argv) {
    if (argc < 3) return 2;
    const std::vector<uint8_t> rom = load(argv[1]), dsp = load(argv[2]);
    std::vector<uint8_t> settings(COURIER_HST_SETTINGS_SIZE), wrong = dsp;
    CHECK(courier_rom_model(rom.data(), rom.size()) == COURIER_MODEL_HST);
    CHECK(courier_settings_size(COURIER_MODEL_HST) == COURIER_HST_SETTINGS_SIZE);
    courier_settings_factory(settings.data(), settings.size());
    for (size_t i = 0; i + 1 < wrong.size(); i += 2) std::swap(wrong[i], wrong[i + 1]);
    CHECK(!courier_new(rom.data(), rom.size(), wrong.data(), wrong.size(), nullptr, 0));

    const auto start = [&](const uint8_t *stored, uint32_t baud, int data = 8, char parity = 'N', unsigned switches = COURIER_SWITCHES_DEFAULT) {
        courier_t *m = courier_new(rom.data(), rom.size(), dsp.data(), dsp.size(), stored, 0);
        if (!m) { std::printf("not the modem's ROMs\n"); std::exit(2); }
        courier_set_switches(m, switches);
        courier_reset(m);
        courier_set_line(m, baud, data, parity, 1);
        courier_set_signals(m, COURIER_DTR | COURIER_RTS);
        run(m, 1500, false);
        return m;
    };
    for (uint32_t baud : {300, 1200, 2400, 4800, 9600, 19200, 38400}) {
        courier_t *m = start(nullptr, baud);
        CHECK(has(command(m, "ATI7"), "HST,V32"));
        CHECK(has(command(m, "ATI4"), ("BAUD=" + std::to_string(baud) + " ").c_str()));
        CHECK((courier_status(m) & COURIER_CTS) && !courier_off_hook(m));
        courier_free(m);
    }
    for (char parity : {'E', 'O', 'M'}) {
        courier_t *m = start(nullptr, 9600, 7, parity);
        std::string page = command(m, "ATI4");
        for (char &c : page) c &= 0x7f; // the eighth is the parity
        CHECK(has(page, (std::string("PARITY=") + parity).c_str()) && has(page, "WORDLEN=7"));
        courier_free(m);
    }

    // The lamp test: all on, and then off from left to right.
    courier_t *m = start(nullptr, 19200);
    CHECK((courier_lamps(m) & (COURIER_LAMP_HS | COURIER_LAMP_MR | COURIER_LAMP_SYN | COURIER_LAMP_ARQ)) == COURIER_LAMP_MR);
    say(m, "ATY5\r");
    int lit[4] = {}; // milliseconds
    const unsigned order[4] = {COURIER_LAMP_HS, COURIER_LAMP_MR, COURIER_LAMP_SYN, COURIER_LAMP_ARQ};
    bool started = false, all = false;
    for (int ms = 0; ms < 6000; ++ms) {
        courier_run(m, 1000);
        const unsigned lamps = courier_lamps(m);
        started = started || (lamps & COURIER_LAMP_HS);
        all = all || !(~lamps & (order[0] | order[1] | order[2] | order[3]));
        if (started) for (int i = 0; i < 4; ++i) if (lit[i] >= 0) lit[i] = lamps & order[i] ? lit[i] + 1 : lit[i] ? -lit[i] : 0; // as it goes out
    }
    CHECK(all && lit[0] < -100 && lit[1] < lit[0] - 100 && lit[2] < lit[1] - 100 && lit[3] < lit[2] - 100);
    CHECK((courier_lamps(m) & (COURIER_LAMP_HS | COURIER_LAMP_MR | COURIER_LAMP_SYN | COURIER_LAMP_ARQ)) == COURIER_LAMP_MR); // MR comes back
    courier_free(m);

    m = start(settings.data(), 19200);
    CHECK(has(command(m, "ATS0?"), "001"));
    CHECK(has(command(m, "ATS0=3S7=45S10=9&W"), "OK"));
    std::memcpy(settings.data(), courier_settings(m), settings.size());
    CHECK(has(command(m, "ATE0"), "ATE0"));
    CHECK(!has(command(m, "ATE1"), "ATE1"));
    CHECK(has(command(m, "ATQ1"), "") && !has(command(m, "AT"), "OK"));
    courier_free(m);
    m = start(settings.data(), 19200);
    CHECK(has(command(m, "ATS7?"), "045") && has(command(m, "ATS10?"), "009")); // S0 is not stored: the switch sets it
    CHECK(has(command(m, "ATS0?"), "001"));
    courier_free(m);
    m = start(settings.data(), 19200, 8, 'N', COURIER_SWITCHES_DEFAULT | COURIER_SWITCH_NO_AUTO_ANSWER);
    CHECK(has(command(m, "ATS0?"), "000") && has(command(m, "ATS7?"), "045"));
    courier_free(m);
    m = start(settings.data(), 19200, 8, 'N', COURIER_SWITCHES_DEFAULT | COURIER_SWITCH_NUMERIC | COURIER_SWITCH_NO_ECHO | COURIER_SWITCH_FACTORY);
    CHECK(command(m, "AT") == "0\r");
    CHECK(!has(command(m, "ATS7?"), "045"));
    command(m, "ATZ");
    CHECK(command(m, "AT") == "0\r"); // it asks for the switches again
    courier_free(m);

    // A call, left for commands with +++, returned to, and ended by DTR.
    Pair p{{start(nullptr, 19200), start(nullptr, 19200)}, {}};
    for (courier_t *e : p.m) CHECK(has(command(e, "AT&F&A3&H1&D2&B1"), "OK"));
    say(p.m[0], "ATX0DT5\r");
    p.pass(2000);
    say(p.m[1], "ATA\r");
    CHECK(p.pass(40000, "CONNECT", "CONNECT"));
    p.pass(2500);
    for (courier_t *e : p.m) CHECK((courier_lamps(e) & COURIER_LAMP_CD) && (courier_lamps(e) & COURIER_LAMP_ARQ) && (courier_lamps(e) & COURIER_LAMP_HS) && !(courier_lamps(e) & COURIER_LAMP_SYN));
    say(p.m[0], "+++");
    CHECK(p.pass(4000, "OK\r\n"));
    p.pass(200);
    CHECK(courier_off_hook(p.m[0]));
    say(p.m[0], "ATO\r");
    CHECK(p.pass(10000, "CONNECT"));
    p.pass(1500);
    say(p.m[0], "back again");
    CHECK(p.pass(5000, nullptr, "back again"));
    // With &R2 it waits for RTS, has the other one wait meanwhile, and loses nothing.
    for (const char *r : {"&R1", "&R2"}) {
        say(p.m[1], "+++");
        CHECK(p.pass(4000, nullptr, "OK\r\n"));
        p.pass(200);
        say(p.m[1], std::string("AT") + r + "O\r");
        CHECK(p.pass(10000, nullptr, "CONNECT"));
        p.pass(1500);
        courier_set_signals(p.m[1], COURIER_DTR);
        std::string sent;
        for (int i = 0; i < 600; ++i) sent += "line " + std::to_string(i) + "\r\n";
        size_t given = 0;
        std::string early;
        for (int ms = 0; ms < 8000; ms += 10) {
            if (given < sent.size() && (courier_status(p.m[0]) & COURIER_CTS)) {
                given += courier_write(p.m[0], reinterpret_cast<const uint8_t *>(sent.data()) + given, std::min<size_t>(19, sent.size() - given));
            }
            p.pass(10);
            early += p.text[1];
        }
        CHECK(early.empty() == !std::strcmp(r, "&R2"));
        courier_set_signals(p.m[1], COURIER_DTR | COURIER_RTS);
        for (int ms = 0; ms < 30000 && early.size() < sent.size(); ms += 10) {
            if (given < sent.size() && (courier_status(p.m[0]) & COURIER_CTS))
                given += courier_write(p.m[0], reinterpret_cast<const uint8_t *>(sent.data()) + given, std::min<size_t>(19, sent.size() - given));
            p.pass(10);
            early += p.text[1];
        }
        CHECK(early == sent);
    }
    courier_set_signals(p.m[0], COURIER_RTS);
    CHECK(p.pass(15000, nullptr, "NO CARRIER"));
    courier_set_signals(p.m[0], COURIER_DTR | COURIER_RTS);
    p.pass(500);
    command(p.m[0], "ATZ");
    CHECK(has(command(p.m[0], "ATI4"), "&C1  &D2") && has(command(p.m[0], "ATS0?"), "001"));
    CHECK(!courier_off_hook(p.m[0]) && !courier_off_hook(p.m[1]));
    // HS is set as a call connects and by nothing else, so it stays as the last call was.
    for (courier_t *e : p.m) CHECK((courier_lamps(e) & (COURIER_LAMP_HS | COURIER_LAMP_MR | COURIER_LAMP_ARQ)) == (COURIER_LAMP_HS | COURIER_LAMP_MR));
    for (courier_t *e : p.m) {
        courier_stats_t s;
        courier_stats(e, &s);
        CHECK(!s.faults && !s.dsp_faults);
        courier_free(e);
    }
    std::printf(failures ? "%d failed\n" : "all passed\n", failures);
    return failures != 0;
}
