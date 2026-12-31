// The external Sportster through the library's interface: it finds the computer's
// speed and format, obeys its eight switches and keeps what AT&W saves.
//   sportster_external_test UPDATE_OR_FLASH DSP_ROM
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

static std::string run(courier_t *m, int limit) {
    std::string text;
    for (int ms = 0; ms < limit; ++ms) {
        courier_run(m, 1000);
        uint8_t b[64];
        for (size_t n; (n = courier_read(m, b, sizeof b));) { text.append(reinterpret_cast<char *>(b), n); ms = 0; }
    }
    return text;
}
static std::string command(courier_t *m, const std::string &s) {
    courier_write(m, reinterpret_cast<const uint8_t *>((s + "\r").data()), s.size() + 1);
    return run(m, 600);
}
static bool has(const std::string &text, const char *what) { return text.find(what) != std::string::npos; }
static std::vector<uint8_t> load(const char *path) {
    std::ifstream f(path, std::ios::binary);
    return {std::istreambuf_iterator<char>(f), {}};
}

int main(int argc, char **argv) {
    if (argc < 3) return 2;
    const auto rom = load(argv[1]), dsp = load(argv[2]);
    const int model = courier_rom_model(rom.data(), rom.size());
    CHECK(model == COURIER_MODEL_SPORTSTER || model == COURIER_MODEL_SPORTSTER_56K || model == COURIER_MODEL_SPORTSTER_SI);
    CHECK(courier_settings_size(model) == (model == COURIER_MODEL_SPORTSTER_SI ? COURIER_MEGAHERTZ_SETTINGS_SIZE : COURIER_SETTINGS_SIZE));
    CHECK(!courier_new(rom.data(), rom.size(), dsp.data(), COURIER_DSP_ROM_SIZE, nullptr, 0)); // cut short

    std::vector<uint8_t> settings;
    const auto start = [&](uint32_t baud, int data = 8, char parity = 'N', unsigned switches = 0) {
        courier_t *m = courier_new(rom.data(), rom.size(), dsp.data(), dsp.size(), settings.empty() ? nullptr : settings.data(), 0);
        if (!m) { std::printf("not a Sportster's ROMs\n"); std::exit(2); }
        if (switches) { courier_set_switches(m, switches); courier_reset(m); }
        courier_set_line(m, baud, data, parity, 1);
        courier_set_signals(m, COURIER_DTR | COURIER_RTS);
        run(m, 1000);
        return m;
    };
    const bool has_switches = model != COURIER_MODEL_SPORTSTER_56K;
    if (model == COURIER_MODEL_SPORTSTER) { // As sold: &F1, and with switch 5 OFF an answer on the first ring.
        courier_t *m = start(115200);
        std::string text = command(m, "ATI4");
        CHECK(has(text, "&B1") && has(text, "&H1") && has(text, "X4") && has(text, "S00=000"));
        CHECK(!(courier_lamps(m) & COURIER_LAMP_AA));
        courier_free(m);
        m = start(115200, 8, 'N', COURIER_SWITCHES_DEFAULT);
        CHECK(has(command(m, "ATI4"), "S00=001"));
        CHECK(courier_lamps(m) & COURIER_LAMP_AA);
        courier_free(m);
    }
    for (uint32_t baud : {300, 1200, 2400, 9600, 19200, 38400, 57600, 115200}) {
        courier_t *m = start(baud);
        CHECK(has(command(m, "AT"), "OK"));
        CHECK(has(command(m, "ATI4"), ("BAUD=" + std::to_string(baud) + " ").c_str()));
        CHECK(courier_status(m) & COURIER_CTS);
        CHECK(!(courier_status(m) & COURIER_DCD) && !courier_off_hook(m));
        courier_free(m);
    }
    for (char parity : {'E', 'O'}) {
        courier_t *m = start(9600, 7, parity);
        std::string text = command(m, "ATI4");
        for (char &c : text) c &= 0x7f;
        CHECK(has(text, parity == 'E' ? "PARITY=E  WORDLEN=7" : "PARITY=O  WORDLEN=7"));
        courier_free(m);
    }
    courier_t *m = start(9600);
    CHECK(has(command(m, "ATI4"), "BAUD=9600 "));
    courier_set_line(m, 57600, 8, 'N', 1); // it follows from one command to the next
    CHECK(has(command(m, "ATI4"), "BAUD=57600 "));
    // Y0: start from what is saved, and not the factory's.
    CHECK(has(command(m, "ATY0E1Q0V1X3S0=2S7=45&C1&D2&W"), "OK"));
    settings.assign(courier_settings(m), courier_settings(m) + courier_settings_size(model));
    uint64_t changes = 1;
    courier_rom(m, &changes);
    CHECK(changes == 0);
    courier_free(m);

    if (!has_switches) { // what was saved is all there is to it
        m = start(9600);
        const std::string text = command(m, "ATI4");
        CHECK(has(text, "&C1") && has(text, "&D2") && has(text, "X3") && has(text, "S00=002") && has(text, "S07=045"));
        courier_free(m);
        std::printf(failures ? "%d failed\n" : "all passed\n", failures);
        return failures != 0;
    }

    // Every switch by itself, from how they are when sold.
    const unsigned sold = COURIER_SWITCH_RESULT_CODES | COURIER_SWITCH_NO_AUTO_ANSWER | COURIER_SWITCH_COMMANDS;
    const auto reply = [&](unsigned switches, const char *s) {
        courier_t *one = start(19200, 8, 'N', switches);
        const std::string text = command(one, s);
        if (switches & COURIER_SWITCH_CARRIER_OVERRIDE) CHECK(courier_status(one) & COURIER_DCD);
        else CHECK(!(courier_status(one) & COURIER_DCD));
        courier_free(one);
        return text;
    };
    std::string text = reply(sold, "ATI4");
    CHECK(has(text, "ATI4") && has(text, "\nOK\r"));
    CHECK(has(text, "&C1") && has(text, "&D2") && has(text, "S00=000") && has(text, "S07=045"));
    CHECK(has(reply(sold | COURIER_SWITCH_DTR_OVERRIDE, "ATI4"), "&D0"));
    text = reply(sold | COURIER_SWITCH_NUMERIC, "AT");
    CHECK(has(text, "0\r") && !has(text, "OK"));
    CHECK(!has(reply(sold & ~COURIER_SWITCH_RESULT_CODES, "AT"), "OK"));
    text = reply(sold | COURIER_SWITCH_NO_ECHO, "AT");
    CHECK(!has(text, "AT") && has(text, "OK"));
    CHECK(has(reply(sold & ~COURIER_SWITCH_NO_AUTO_ANSWER, "ATI4"), "S00=002"));
    CHECK(has(reply(sold | COURIER_SWITCH_CARRIER_OVERRIDE, "ATI4"), "&C0"));
    CHECK(!has(reply(sold | COURIER_SWITCH_FACTORY, "ATI4"), "S07=045"));
    CHECK(!has(reply(sold & ~COURIER_SWITCH_COMMANDS, "AT"), "OK"));

    std::printf(failures ? "%d failed\n" : "all passed\n", failures);
    return failures != 0;
}
