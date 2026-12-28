// Type AT commands at a Courier and print what it says.
//   courier_at ROM DSP_ROM|- SETTINGS|- BAUD COMMAND...
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

#include "courieremulib.h"

static std::vector<uint8_t> load(const char *path) {
    std::ifstream f(path, std::ios::binary);
    return {std::istreambuf_iterator<char>(f), {}};
}

int main(int argc, char **argv) {
    if (argc < 6) { std::fprintf(stderr, "usage: courier_at ROM DSP_ROM|- SETTINGS|- BAUD COMMAND...\n"); return 2; }
    const auto rom = load(argv[1]), dsp = load(argv[2]), settings = load(argv[3]);
    courier_t *m = courier_new(rom.data(), rom.size(), dsp.empty() ? nullptr : dsp.data(), dsp.size(), settings.size() == courier_settings_size(courier_rom_model(rom.data(), rom.size())) ? settings.data() : nullptr,
                               COURIER_BOARD_INTERNAL);
    if (!m) { std::fprintf(stderr, "not a Courier ROM\n"); return 2; }
    const auto began = std::chrono::steady_clock::now();
    courier_set_line(m, uint32_t(std::atoi(argv[4])), 8, 'N', 1);
    courier_set_signals(m, COURIER_DTR | COURIER_RTS);
    int bad = 0;
    double seconds = 0;
    const auto step = [&](std::string &text) {
        courier_run(m, 1000);
        seconds += 0.001;
        uint8_t b[256];
        for (size_t n; (n = courier_read(m, b, sizeof b));) for (size_t i = 0; i < n; ++i) text += char(b[i] & 0x7f);
    };
    std::string text;
    while (seconds < 10) step(text);
    for (int i = 5; i < argc; ++i) {
        const std::string command = std::string(argv[i]) + "\r";
        text.clear();
        courier_write(m, reinterpret_cast<const uint8_t *>(command.data()), command.size());
        // Give up after three quiet seconds, however long the answer is.
        double heard = seconds;
        size_t length = 0;
        while (seconds < heard + 3 && text.find("\nOK\r\n") == std::string::npos && text.find("\nERROR\r\n") == std::string::npos) {
            step(text);
            if (text.size() != length) { length = text.size(); heard = seconds; }
        }
        // A blank 3453 serial number can include NUL bytes before the final OK.
        std::fwrite(text.data(), 1, text.size(), stdout);
        if (text.find("\nOK\r\n") == std::string::npos) { std::fprintf(stderr, "[no OK to %s]\n", argv[i]); ++bad; }
        for (int ms = 0; ms < 200; ++ms) step(text);
    }
    courier_stats_t s;
    courier_stats(m, &s);
    std::fprintf(stderr, "%.1f s of modem in %.2f s; %llu instructions, %llu faults, at %04x:%04x, lamps %02x; interrupts", seconds,
                 std::chrono::duration<double>(std::chrono::steady_clock::now() - began).count(),
                 (unsigned long long)s.instructions, (unsigned long long)s.faults, s.cs, s.ip, courier_lamps(m));
    for (int i = 0; i < 32; ++i) if (s.interrupts[i]) std::fprintf(stderr, " %02x:%llu", i, (unsigned long long)s.interrupts[i]);
    std::fprintf(stderr, "\nDSP at %04x after %llu instructions, codec %u Hz\n", s.dsp_pc, (unsigned long long)s.dsp_instructions, s.codec_rate);
    courier_free(m);
    return bad;
}
