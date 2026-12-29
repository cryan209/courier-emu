// Boots a Courier ROM and talks to it.   courier_test ROM [DSP_ROM]
// Without the DSP's ROM it is quicker. The V.92 model has to have it.
#include <algorithm>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

#include "courieremulib.h"

static int failures = 0;
static void check(bool ok, const std::string &what, const std::string &got = "") {
    std::printf("%s %s\n", ok ? "ok  " : "FAIL", what.c_str());
    if (!ok) { ++failures; if (!got.empty()) std::printf("     got: %s\n", got.c_str()); }
}

static std::string listen(courier_t *m, int ms) {
    std::string text;
    uint8_t b[256];
    for (int quiet = 0, all = 0; quiet < ms && all < 20000; ++quiet, ++all) {
        courier_run(m, 1000);
        for (size_t n; (n = courier_read(m, b, sizeof b)); quiet = 0)
            for (size_t i = 0; i < n; ++i) text += char(b[i] & 0x7f);
    }
    return text;
}
static std::string say(courier_t *m, const std::string &command) {
    const std::string line = command + "\r";
    courier_write(m, reinterpret_cast<const uint8_t *>(line.data()), line.size());
    return listen(m, 1000);
}
static bool has(const std::string &text, const char *part) { return text.find(part) != std::string::npos; }

int main(int argc, char **argv) {
    if (argc < 2 || argc > 3) { std::fprintf(stderr, "usage: courier_test ROM [DSP_ROM]\n"); return 2; }
    const auto load = [](const char *path) {
        std::ifstream file(path, std::ios::binary);
        return std::vector<uint8_t>{std::istreambuf_iterator<char>(file), {}};
    };
    const std::vector<uint8_t> rom = load(argv[1]), good = argc > 2 ? load(argv[2]) : std::vector<uint8_t>();
    const uint8_t *given = good.empty() ? nullptr : good.data();

    const int model = courier_rom_model(rom.data(), rom.size());
    const bool v92 = model == COURIER_MODEL_V92;
    const size_t size = courier_settings_size(model); // of the settings

    check(!courier_new(nullptr, 0, nullptr, 0, nullptr, COURIER_BOARD_INTERNAL), "no ROM is refused");
    const std::vector<uint8_t> blank(rom.size(), 0xff);
    check(!courier_new(blank.data(), blank.size(), nullptr, 0, nullptr, COURIER_BOARD_INTERNAL), "a blank ROM is refused");
    std::vector<uint8_t> dsp(v92 ? COURIER_V92_DSP_ROM_SIZE : COURIER_DSP_ROM_SIZE, 0);
    check(!courier_new(rom.data(), rom.size(), dsp.data(), dsp.size(), nullptr, COURIER_BOARD_INTERNAL), "a blank DSP ROM is refused");

    // One that branches to an opcode that does not exist, in a delay slot and
    // not. It must stop the DSP and nothing else, each time it is reset.
    for (uint8_t branch : {0x79, 0x7d}) {
        const uint8_t bad[] = {0x80, 0x79, 0x02, 0x00, 0x80, branch, 0x04, 0x00, 0x57, 0xbe, 0x57, 0xbe};
        std::copy(std::begin(bad), std::end(bad), dsp.begin());
        courier_t *broken = courier_new(rom.data(), rom.size(), dsp.data(), dsp.size(), nullptr, COURIER_BOARD_INTERNAL);
        courier_set_signals(broken, COURIER_DTR | COURIER_RTS);
        courier_set_line(broken, 9600, 8, 'N', 1);
        listen(broken, 6000);
        courier_stats_t s;
        courier_stats(broken, &s);
        const uint64_t before = s.dsp_faults;
        // The V.92 firmware goes no further than its test of the DSP.
        check(before > 0 && (v92 || has(say(broken, "AT"), "OK")), "a DSP that fails leaves the modem running");
        courier_reset(broken);
        listen(broken, 6000);
        courier_stats(broken, &s);
        check(s.dsp_faults > before, "and starts again when it is reset");
        courier_free(broken);
    }

    // A program that has gone astray, into nothing but prefixes.
    {
        std::vector<uint8_t> astray = rom;
        std::fill(astray.begin() + 0x10000, astray.begin() + 0x20000, 0x26);
        const uint8_t jump[] = {0xea, 0x00, 0x00, 0x00, 0x90}; // to 9000:0000
        std::copy(std::begin(jump), std::end(jump), astray.end() - 12);
        courier_t *lost = courier_new(astray.data(), astray.size(), given, good.size(), nullptr, COURIER_BOARD_INTERNAL);
        if (lost) courier_run(lost, 100000);
        courier_stats_t s{};
        if (lost) courier_stats(lost, &s);
        check(lost && s.faults > 0, "a firmware that fails does not hang the caller");
        courier_free(lost);
    }

    courier_t *m = courier_new(rom.data(), rom.size(), given, good.size(), nullptr, COURIER_BOARD_INTERNAL);
    if (!m) { std::fprintf(stderr, "not a Courier ROM\n"); return 2; }

    courier_set_line(m, 115200, 8, 'N', 1);
    courier_set_signals(m, COURIER_DTR | COURIER_RTS);
    listen(m, 6000);

    // The firmware measures each start bit for itself, so changing speed
    // between commands is what a real computer does.
    for (uint32_t baud : {115200, 57600, 38400, 19200, 9600, 4800, 2400, 1200, 300}) {
        courier_set_line(m, baud, 8, 'N', 1);
        const std::string got = say(m, "AT");
        check(has(got, "OK"), "AT at " + std::to_string(baud), got);
    }
    courier_set_line(m, 9600, 7, 'E', 1);
    std::string got = say(m, "ATI4");
    check(has(got, "BAUD=9600   PARITY=E  WORDLEN=7"), "it recognises 9600 7E1", got);
    courier_set_line(m, 38400, 8, 'N', 1);
    got = say(m, "ATI4");
    check(has(got, "BAUD=38400  PARITY=N  WORDLEN=8"), "and 38400 8N1", got);
    got = say(m, "ATI3");
    check(has(got, "USRobotics Courier V.Everything"), "ATI3 names it", got);
    check(has(say(m, "ATX99"), "ERROR"), "a setting out of range is an error");

    // The way a real Courier has it: the command, its CR, then the answer.
    got = say(m, "ATS7?");
    check(got.find("ATS7?\r\r\n") == 0, "commands are echoed", got);
    say(m, "ATE0");
    got = say(m, "ATS7?");
    check(got.find("\r\n") == 0 && !has(got, "ATS7"), "but not after ATE0", got);
    check(say(m, "ATE1").find("ATE1") != 0 && say(m, "AT").find("AT\r") == 0, "and are again after ATE1");

    say(m, "ATS7=45S11=77&W");
    const std::vector<uint8_t> saved(courier_settings(m), courier_settings(m) + size);
    courier_reset(m);
    listen(m, 6000);
    got = say(m, "ATS7?S11?");
    check(has(got, "045") && has(got, "077"), "&W survives a hardware reset", got);
    courier_free(m);

    m = courier_new(rom.data(), rom.size(), given, good.size(), saved.data(), COURIER_BOARD_INTERNAL);
    courier_set_line(m, 57600, 8, 'N', 1);
    courier_set_signals(m, COURIER_DTR | COURIER_RTS);
    listen(m, 6000);
    got = say(m, "ATS7?S11?");
    check(has(got, "045") && has(got, "077"), "and being given to a new modem", got);

    // The firmware and the settings functions have to agree on every field:
    // what one writes the other reads.
    struct Setting { const char *name; int value; const char *shown; };
    static const Setting SETTINGS[] = {
        {"B", 1, "B1"}, {"F", 0, "F0"}, {"L", 3, "L3"}, {"M", 2, "M2"}, {"X", 4, "X4"}, {"&A", 1, "&A1"}, {"&B", 2, "&B2"},
        {"&G", 1, "&G1"}, {"&H", 2, "&H2"}, {"&I", 5, "&I5"}, {"&K", 3, "&K3"}, {"&L", 0, "&L0"}, {"&M", 5, "&M5"},
        {"&N", 38, "&N38"}, {"&P", 0, "&P0"}, {"&R", 1, "&R1"}, {"&S", 4, "&S4"}, {"&T", 4, "&T4"}, {"&U", 16, "&U16"},
        {"&Y", 3, "&Y3"}, {"S0", 7, "S00=007"}, {"S2", 44, "S02=044"}, {"S15", 8, "S15=008"}, {"S19", 21, "S19=021"},
        {"S21", 11, "S21=011"}, {"S29", 22, "S29=022"}, {"S31", 9, "S31=009"}, {"S44", 16, "S44=016"}, {"S51", 1, "S51=001"},
        {"S53", 2, "S53=002"}, {"S61", 3, "S61=003"}, {"S69", 1, "S69=001"}};
    const char number[] = "T9,W(03)555-1234;*#@!/PR";
    std::vector<uint8_t> settings(size);
    uint8_t *image = settings.data();
    courier_settings_factory(image, size);
    check(courier_settings_valid(image, size), "the factory settings are valid");
    // Older versions have not all of them, or fewer values.
    std::vector<Setting> had;
    const std::string listed = say(m, "ATI5");
    for (const auto &x : SETTINGS) {
        std::string command = std::string("AT") + x.name;
        got = say(m, command + (x.name[0] == 'S' ? "=" : "") + std::to_string(x.value) + "&W");
        if (has(got, "ERROR") || (x.name[0] == 'S' && !has(listed, std::string(x.shown, 4).c_str())) ||
            (x.shown == std::string("S69=001") && !has(listed, "S61="))) {
            std::printf("--   not in this version: %s\n", x.shown); // 6.5.4 keeps S69 somewhere else
            continue;
        }
        had.push_back(x);
        courier_settings_set(image, size, x.name, x.value);
        check(courier_settings_get(courier_settings(m), size, x.name) == x.value, command + " is where we look for it");
    }
    check(courier_settings_set(image, size, "S1", 1) < 0 && courier_settings_set(image, size, "X", 8) < 0, "what cannot be stored is refused");
    say(m, std::string("AT&Z5=") + number);
    char stored[COURIER_PHONE_LENGTH + 1];
    courier_settings_get_phone(courier_settings(m), size, 5, stored);
    check(!std::strcmp(stored, number), "a telephone number the firmware stored", stored);
    check(!courier_settings_set_phone(image, size, 0, number) && !courier_settings_set_phone(image, size, 5, "123456789012345678901234567890123456"), "storing two");
    check(courier_settings_set_phone(image, size, 1, "12x") < 0, "a letter that is not dialled is refused");
    courier_free(m);
    m = courier_new(rom.data(), rom.size(), given, good.size(), image, COURIER_BOARD_INTERNAL);
    courier_set_switches(m, COURIER_SWITCHES_DEFAULT | COURIER_SWITCH_NO_ECHO | COURIER_SWITCH_DTR_OVERRIDE);
    courier_reset(m);
    courier_set_line(m, 57600, 8, 'N', 1);
    courier_set_signals(m, COURIER_DTR | COURIER_RTS);
    listen(m, 6000);
    got = say(m, "ATI5");
    check(had.size() + 4 >= std::size(SETTINGS), "it has nearly all of them");
    for (const auto &x : had) check(has(got, x.shown), std::string("the firmware reads ") + x.shown, got);
    check(has(got, number) && has(got, "123456789012345678901234567890123456"), "and both numbers", got);
    got = say(m, "ATI4");
    check(has(got, "E0") && has(got, "&D0"), "the option switches count", got);

    courier_stats_t stats;
    courier_stats(m, &stats);
    check(stats.faults == 0, "no processor faults");
    courier_free(m);
    // What it was sold with: each left out in turn, as the firmware has it when it starts.
    struct Feature { int value; const char *ask, *shown; };
    static const Feature OPTIONS[] = {{COURIER_FEATURE_FAX, "AT+FCLASS=?", "2.0"}, {COURIER_FEATURE_TERBO, "ATY14", ",031,"},
        {COURIER_FEATURE_V90, "ATI7", v92 ? "V90" : "x2"}};
    courier_settings_factory(image, size);
    const int all = courier_settings_get(image, size, "FEATURES");
    check(all == (COURIER_FEATURE_FAX | COURIER_FEATURE_TERBO | COURIER_FEATURE_V90), "a new modem has every feature");
    check(courier_settings_set(image, size, "FEATURES", 1) < 0 && courier_settings_set(image, size, "FEATURES", 8) < 0, "and what is none is refused");
    for (const auto &x : OPTIONS) for (const bool on : {true, false}) {
        courier_settings_set(image, size, "FEATURES", on ? all : all & ~x.value);
        m = courier_new(rom.data(), rom.size(), given, good.size(), image, COURIER_BOARD_INTERNAL);
        courier_set_line(m, 57600, 8, 'N', 1);
        courier_set_signals(m, COURIER_DTR | COURIER_RTS);
        listen(m, 6000);
        got = say(m, x.ask);
        // Not every version has x2, and some have it always.
        const bool ever = has(got, x.shown), fixed = !v92 && x.value == COURIER_FEATURE_V90;
        check(courier_settings_valid(image, size) && (ever == on || fixed), std::string(x.shown) + (on ? " with" : " without") + " the feature", got);
        courier_free(m);
    }
    // Every country that the firmware has a name for.
    char country[COURIER_COUNTRY_LENGTH + 1] = "";
    check(courier_rom_country(rom.data(), rom.size(), 0, country) == 0 && std::string(country) == "US/Canada", "the first country", country);
    for (int i = 0; !courier_rom_country(rom.data(), rom.size(), i, country); ++i) {
        courier_settings_factory(image, size);
        check(courier_settings_set_country(image, size, rom.data(), rom.size(), i) == 0, "a country it has");
        m = courier_new(rom.data(), rom.size(), given, good.size(), image, COURIER_BOARD_EXTERNAL);
        courier_set_line(m, 57600, 8, 'N', 1);
        courier_set_signals(m, COURIER_DTR | COURIER_RTS);
        listen(m, 3500);
        got = say(m, "ATI7");
        check(has(got, country), std::string("the firmware as ") + country, got);
        got = say(m, "ATDT1"); // not ATH1, which Germany and some others do not allow
        check(courier_off_hook(m), "and off hook there", got);
        say(m, "\r");
        say(m, "AT&F1&W"); // its own opinion of them
        listen(m, 1500);
        for (const char *x : {"S6", "S7", "S8", "S11"})
            check(courier_settings_get(image, size, x) == courier_settings_get(courier_settings(m), size, x), std::string("the ") + x + " of this country");
        const int level = courier_settings_get(courier_settings(m), size, "S39");
        check(courier_settings_get(image, size, "S39") == level || !level, "its level", std::to_string(level));
        courier_free(m);
    }
    check(courier_settings_set_country(image, size, rom.data(), rom.size(), 0xff) < 0, "and one that it does not have is refused");
    // Each option switch on both boards, turned over from the default.
    struct Switch { unsigned mask; const char *ask, *normal, *turned; };
    static const Switch TURNED[] = {
        {COURIER_SWITCH_DTR_OVERRIDE, "ATI4", "&D2", "&D0"}, {COURIER_SWITCH_NUMERIC, "ATI4", "V1", "V0"},
        {COURIER_SWITCH_RESULT_CODES, "ATI4", "Q0", "Q1"}, {COURIER_SWITCH_NO_ECHO, "ATI4", "E1", "E0"},
        {COURIER_SWITCH_NO_AUTO_ANSWER, "ATI4", "S00=001", "S00=000"}, {COURIER_SWITCH_CARRIER_OVERRIDE, "ATI4", "&C1", "&C0"},
        {COURIER_SWITCH_QUIET_ANSWER, "ATI4", "Q0", "Q2"}, {COURIER_SWITCH_ESCAPE, "ATS14?", "", "000"},
        {COURIER_SWITCH_FACTORY, "ATI4", "X7", "X1"}, {COURIER_SWITCH_COMMANDS, "ATI4", "V1", ""}};
    for (int board : {COURIER_BOARD_INTERNAL, COURIER_BOARD_EXTERNAL}) {
        const std::string where = board == COURIER_BOARD_INTERNAL ? " (internal)" : " (external)";
        const auto start = [&](unsigned switches, unsigned signals) {
            courier_t *n = courier_new(rom.data(), rom.size(), given, good.size(), nullptr, board);
            courier_set_switches(n, switches);
            courier_set_line(n, 9600, 8, 'N', 1);
            courier_set_signals(n, signals);
            listen(n, 6000);
            return n;
        };
        m = start(COURIER_SWITCHES_DEFAULT, COURIER_DTR | COURIER_RTS);
        const std::string normal = say(m, "ATI4");
        check(!(courier_status(m) & COURIER_DCD), "no carrier" + where);
        courier_set_signals(m, COURIER_RTS);
        listen(m, 1000);
        check(!has(say(m, "ATI4"), "V1"), "without DTR it takes no commands" + where);
        courier_free(m);
        for (const Switch &x : TURNED) {
            if (v92 && x.mask == COURIER_SWITCH_QUIET_ANSWER) continue; // its pin has not been found
            m = start(COURIER_SWITCHES_DEFAULT ^ x.mask, COURIER_DTR | COURIER_RTS);
            got = say(m, x.ask);
            char what[64];
            std::snprintf(what, sizeof what, "switch %03x", x.mask);
            check(has(normal, x.normal) && (*x.turned ? has(got, x.turned) : !has(got, x.normal)), what + where, got);
            if (x.mask == COURIER_SWITCH_CARRIER_OVERRIDE) check(courier_status(m) & COURIER_DCD, "and carrier detect is on" + where);
            if (x.mask == COURIER_SWITCH_DTR_OVERRIDE) {
                courier_set_signals(m, COURIER_RTS);
                listen(m, 1000);
                check(has(say(m, "ATI4"), "V1"), "and it takes commands without DTR" + where);
            }
            courier_free(m);
        }
    }
    std::printf("%d failed\n", failures);
    return failures != 0;
}
