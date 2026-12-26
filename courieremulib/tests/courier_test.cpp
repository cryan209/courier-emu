// Boots a Courier 403 ROM and talks to it.   courier_test ROM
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
    for (int quiet = 0; quiet < ms; ++quiet) {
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
    if (argc != 2) { std::fprintf(stderr, "usage: courier_test ROM\n"); return 2; }
    std::ifstream file(argv[1], std::ios::binary);
    const std::vector<uint8_t> rom{std::istreambuf_iterator<char>(file), {}};

    check(!courier_new(nullptr, 0, nullptr, 0, nullptr, COURIER_BOARD_INTERNAL), "no ROM is refused");
    const std::vector<uint8_t> blank(COURIER_ROM_SIZE, 0xff);
    check(!courier_new(blank.data(), blank.size(), nullptr, 0, nullptr, COURIER_BOARD_INTERNAL), "a blank ROM is refused");
    std::vector<uint8_t> dsp(COURIER_DSP_ROM_SIZE, 0);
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
        check(before > 0 && has(say(broken, "AT"), "OK"), "a DSP that fails leaves the modem running");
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
        courier_t *lost = courier_new(astray.data(), astray.size(), nullptr, 0, nullptr, COURIER_BOARD_INTERNAL);
        if (lost) courier_run(lost, 100000);
        courier_stats_t s{};
        if (lost) courier_stats(lost, &s);
        check(lost && s.faults > 0, "a firmware that fails does not hang the caller");
        courier_free(lost);
    }

    courier_t *m = courier_new(rom.data(), rom.size(), nullptr, 0, nullptr, COURIER_BOARD_INTERNAL);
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
    const std::vector<uint8_t> saved(courier_settings(m), courier_settings(m) + COURIER_SETTINGS_SIZE);
    courier_reset(m);
    listen(m, 6000);
    got = say(m, "ATS7?S11?");
    check(has(got, "045") && has(got, "077"), "&W survives a hardware reset", got);
    courier_free(m);

    m = courier_new(rom.data(), rom.size(), nullptr, 0, saved.data(), COURIER_BOARD_INTERNAL);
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
    uint8_t image[COURIER_SETTINGS_SIZE];
    courier_settings_factory(image);
    check(courier_settings_valid(image), "the factory settings are valid");
    for (const auto &x : SETTINGS) {
        courier_settings_set(image, x.name, x.value);
        std::string command = std::string("AT") + x.name;
        say(m, command + (x.name[0] == 'S' ? "=" : "") + std::to_string(x.value) + "&W");
        check(courier_settings_get(courier_settings(m), x.name) == x.value, command + " is where we look for it");
    }
    check(courier_settings_set(image, "S1", 1) < 0 && courier_settings_set(image, "X", 8) < 0, "what cannot be stored is refused");
    say(m, std::string("AT&Z5=") + number);
    char stored[COURIER_PHONE_LENGTH + 1];
    courier_settings_get_phone(courier_settings(m), 5, stored);
    check(!std::strcmp(stored, number), "a telephone number the firmware stored", stored);
    check(!courier_settings_set_phone(image, 0, number) && !courier_settings_set_phone(image, 5, "123456789012345678901234567890123456"), "storing two");
    check(courier_settings_set_phone(image, 1, "12x") < 0, "a letter that is not dialled is refused");
    courier_free(m);
    m = courier_new(rom.data(), rom.size(), nullptr, 0, image, COURIER_BOARD_INTERNAL);
    courier_set_switches(m, COURIER_SWITCH_RESULT_CODES | COURIER_SWITCH_NO_ECHO | COURIER_SWITCH_DTR_OVERRIDE);
    courier_reset(m);
    courier_set_line(m, 57600, 8, 'N', 1);
    courier_set_signals(m, COURIER_DTR | COURIER_RTS);
    listen(m, 6000);
    got = say(m, "ATI5");
    for (const auto &x : SETTINGS) check(has(got, x.shown), std::string("the firmware reads ") + x.shown, got);
    check(has(got, number) && has(got, "123456789012345678901234567890123456"), "and both numbers", got);
    got = say(m, "ATI4");
    check(has(got, "E0") && has(got, "&D0"), "the option switches count", got);

    courier_stats_t stats;
    courier_stats(m, &stats);
    check(stats.faults == 0, "no processor faults");
    courier_free(m);
    std::printf("%d failed\n", failures);
    return failures != 0;
}
