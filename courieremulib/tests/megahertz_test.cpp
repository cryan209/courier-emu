// The Megahertz card through the library's interface: commands at several speeds,
// settings that AT&W saves and a new
// modem starts with, and the cables to a cellular telephone.
//   megahertz_test FLASH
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

static std::string run(courier_t *m, int limit, bool result) {
    std::string text;
    for (int ms = 0; ms < limit; ++ms) {
        courier_run(m, 1000);
        uint8_t b[64];
        for (size_t n; (n = courier_read(m, b, sizeof b));) { text.append(reinterpret_cast<char *>(b), n); ms = 0; }
        if (result && (text.find("\nOK\r\n") != std::string::npos || text.find("\nERROR\r\n") != std::string::npos)) break;
    }
    return text;
}
static std::string command(courier_t *m, const std::string &s) {
    courier_write(m, reinterpret_cast<const uint8_t *>((s + "\r").data()), s.size() + 1);
    const std::string reply = run(m, 5000, true);
    run(m, 200, false); // it misses what comes right behind a result code
    return reply;
}
static bool has(const std::string &text, const char *what) { return text.find(what) != std::string::npos; }

int main(int argc, char **argv) {
    std::ifstream f(argc > 1 ? argv[1] : "", std::ios::binary);
    const std::vector<uint8_t> rom((std::istreambuf_iterator<char>(f)), {});
    const int model = courier_rom_model(rom.data(), rom.size());
    CHECK(model == (rom.size() > COURIER_XJ1560_ROM_SIZE ? COURIER_MODEL_MEGAHERTZ : COURIER_MODEL_XJ1560));
    CHECK(courier_settings_size(model) == COURIER_MEGAHERTZ_SETTINGS_SIZE);
    std::vector<uint8_t> settings(COURIER_MEGAHERTZ_SETTINGS_SIZE), wrong(COURIER_DSP_ROM_SIZE);
    courier_settings_factory(settings.data(), settings.size());
    CHECK(!courier_new(rom.data(), rom.size(), wrong.data(), wrong.size(), nullptr, 0));

    const auto start = [&](const uint8_t *stored, uint32_t baud) {
        courier_t *m = courier_new(rom.data(), rom.size(), nullptr, 0, stored, 0);
        if (!m) { std::printf("not the card's flash\n"); std::exit(2); }
        courier_set_line(m, baud, 8, 'N', 1);
        courier_set_signals(m, COURIER_DTR | COURIER_RTS);
        run(m, 1000, false);
        return m;
    };
    for (uint32_t baud : {300, 1200, 19200, 115200}) {
        courier_t *m = start(nullptr, baud);
        CHECK(has(command(m, "ATI3"), model == COURIER_MODEL_XJ1560 ? "XJ/CC1560" : " Modem"));
        CHECK(has(command(m, "ATI4"), ("BAUD=" + std::to_string(baud) + " ").c_str()));
        CHECK(courier_status(m) & COURIER_CTS);
        CHECK(!(courier_status(m) & COURIER_DCD) && !courier_off_hook(m));
        courier_free(m);
    }

    uint64_t changes = 1;
    courier_t *m = start(settings.data(), 115200);
    CHECK(has(command(m, "ATS0?"), "000"));
    // The V.90 firmware starts with the factory profile unless told not to.
    CHECK(has(command(m, "ATY0S0=3S7=45&W"), "OK"));
    std::memcpy(settings.data(), courier_settings(m), settings.size());
    courier_rom(m, &changes);
    CHECK(changes == 0); // the settings are not firmware
    command(m, "ATS0=1");
    courier_reset(m);
    run(m, 1000, false);
    CHECK(has(command(m, "ATS0?"), "003"));
    // Often enough to fill the block, which it then has to erase.
    for (int i = 0; i < 40; ++i) CHECK(has(command(m, "ATS0=" + std::to_string(i % 9) + "&W"), "OK"));
    // And erases nothing else.
    const uint8_t *now = courier_rom(m, &changes);
    const size_t block = size_t(courier_settings(m) - now);
    CHECK(changes == 0 && block + settings.size() <= rom.size());
    CHECK(!std::memcmp(now, rom.data(), block));
    CHECK(std::equal(rom.begin() + block + settings.size(), rom.end(), now + block + settings.size()));
    std::vector<uint8_t> later(courier_settings(m), courier_settings(m) + settings.size());
    courier_free(m);

    m = start(settings.data(), 115200);
    CHECK(has(command(m, "ATS0?"), "003"));
    CHECK(has(command(m, "ATS7?"), "045"));
    courier_free(m);
    m = start(later.data(), 115200);
    CHECK(has(command(m, "ATS0?"), "003")); // 39 % 9
    CHECK(has(command(m, "ATS7?"), "045"));
    courier_free(m);
    m = start(nullptr, 57600);
    if (model == COURIER_MODEL_XJ1560) {
        CHECK(courier_set_cable(m, COURIER_CABLE_NOKIA) == -1 && courier_set_cable(m, COURIER_CABLE_NONE) == 0);
    } else {
        const struct { int cable; const char *says, *line; } cables[] = {
            {COURIER_CABLE_MOTOROLA, "Motorola Cable", "LINE=MOTOROLA CELLULAR"}, {COURIER_CABLE_NOKIA, "Nokia Cable", "LINE=NOKIA CELLULAR"},
            {COURIER_CABLE_ERICSSON, "Ericsson Cable", "LINE=ERICSSON CELLULAR"}, {COURIER_CABLE_TEST, "Test Cable", "LINE=LAND LINE"}};
        CHECK(courier_set_cable(m, COURIER_CABLE_TEST + 1) == -1);
        for (const auto &c : cables) {
            CHECK(courier_set_cable(m, c.cable) == 0);
            CHECK(has(run(m, 3000, false), c.says));
            CHECK(has(command(m, "ATI4"), c.line));
            CHECK(courier_set_cable(m, COURIER_CABLE_NONE) == 0);
            CHECK(has(run(m, 3000, false), "Removed"));
            CHECK(has(command(m, "ATI4"), "LINE=LAND LINE"));
        }
        // One that is in when the modem starts.
        courier_set_cable(m, COURIER_CABLE_NOKIA);
        courier_reset(m);
        CHECK(has(run(m, 3000, false), "Nokia Cable"));
    }
    courier_free(m);
    std::printf(failures ? "%d failed\n" : "all passed\n", failures);
    return failures != 0;
}
