// Boot the Vi, query the supervisor and exercise the separate voice codec.
#include "courieremulib.h"
#include "../src/voice_lpc.hpp"
#include "../src/voice_level.hpp"
#include "../src/voice_trace.hpp"
#include <cstdio>
#include <fstream>
#include <iterator>
#include <memory>
#include <string>
#include <vector>

static std::vector<uint8_t> load(const char *path) {
    std::ifstream f(path, std::ios::binary);
    return {std::istreambuf_iterator<char>(f), {}};
}

int main(int argc, char **argv) {
    if (argc != 3) return 2;
    // Captured Vi sequence around a 60 ms skip, wrap, then repeat.
    // Polling the same frame multiple times must count it only once.
    courier_board::VoiceTrace trace;
    for (unsigned header : {61u, 1u, 3u, 3u}) {
        const unsigned status = header == 1 ? 2 : trace.played == 3 ? 4 : 0;
        for (unsigned frame : {1u, 1u, 2u, 2u}) trace.observe_playout(frame, header, status);
    }
    if (trace.played != 4 || trace.skips != 1 || trace.repeats != 1) return 1;
    // The delayed handset sees a burst 48 samples after the detector.
    courier_board::VoiceLevel level;
    for (int i = 0; i < 200; ++i) level.observe(2000);
    if (level.gain() != 1) return 1;
    for (int i = 0; i < 108; ++i) {
        level.observe(i < 60 ? -25000 : 0);
        if (i >= 48 && (level.gain() < 0.119 || level.gain() > 0.13)) return 1;
    }
    for (int i = 0; i < 1000; ++i) level.observe(1000);
    if (level.gain() < 0.999) return 1;
    // Vi frame 314 of the muted-peer control. Both endpoints are stable,
    // but their second interpolation drives the synthesis loop unstable.
    using courier_board::stable_predictor;
    if (!stable_predictor({-639, -127, -431, -630, -1115, -573, -2122, 580}) ||
        !stable_predictor({-191, -1031, 1332, 907, -121, -1460, -3581, 8015}) ||
        stable_predictor({-340, -730, 744, 395, -452, -1164, -3095, 5537}) ||
        stable_predictor({0, 0, 0, 0, 0, 0, 0, 4096})) return 1;
    const auto rom = load(argv[1]), dsp = load(argv[2]);
    // Exercise both the packed-ROM loader and its second reset-vector check.
    if (dsp.size() == COURIER_DSP_ROM_SIZE) {
        auto packed = dsp;
        packed.insert(packed.end(), dsp.begin(), dsp.end());
        auto *both = courier_new(rom.data(), rom.size(), packed.data(), packed.size(), nullptr, COURIER_BOARD_INTERNAL);
        if (!both) return 1;
        courier_free(both);
        packed[dsp.size()] = 0;
        both = courier_new(rom.data(), rom.size(), packed.data(), packed.size(), nullptr, COURIER_BOARD_INTERNAL);
        if (both) { courier_free(both); return 1; }
    }
    std::unique_ptr<courier_t, decltype(&courier_free)> modem(
        courier_new(rom.data(), rom.size(), dsp.data(), dsp.size(), nullptr, COURIER_BOARD_INTERNAL), courier_free);
    auto *m = modem.get();
    if (!m) return 2;
    courier_set_line(m, 57600, 8, 'N', 1);
    courier_set_signals(m, COURIER_DTR | COURIER_RTS);
    courier_run(m, 10000000);
    const auto check = [&](std::string command, const char *expected) {
        command += '\r';
        if (courier_write(m, reinterpret_cast<const uint8_t *>(command.data()), command.size()) != command.size()) return false;
        courier_run(m, command.find("&W") == std::string::npos ? 300000 : 3000000);
        uint8_t bytes[4096];
        const size_t n = courier_read(m, bytes, sizeof bytes);
        const std::string reply(reinterpret_cast<char *>(bytes), n);
        std::fwrite(bytes, 1, n, stdout);
        return reply.find(expected) != std::string::npos && reply.find("\nOK\r\n") != std::string::npos;
    };
    if (!check("ATI3", "Sportster Vi 33600 DSVD FAX") ||
        !check("AT-SSE=1", "OK") || !check("AT-SSE?", "\n1\r") ||
        !check("AT-SSE=0", "OK") || !check("AT-SSE?", "\n0\r")) return 1;
    // Its settings chip says that it may fax, and keeps what AT&W saves.
    if (!check("AT+FCLASS=1", "OK") || !check("AT+FTM=?", "24,48,72,96") || !check("AT+FCLASS=0", "OK") ||
        !check("ATS0=3&W", "OK") || !check("ATS0=0", "OK")) return 1;
    {
        std::unique_ptr<courier_t, decltype(&courier_free)> again(
            courier_new(rom.data(), rom.size(), dsp.data(), dsp.size(), courier_settings(m), COURIER_BOARD_INTERNAL), courier_free);
        m = again.get();
        courier_set_line(m, 57600, 8, 'N', 1);
        courier_set_signals(m, COURIER_DTR | COURIER_RTS);
        courier_run(m, 10000000);
        const bool kept = check("ATS0?", "\n003\r") && check("AT+FCLASS=1", "OK");
        m = modem.get();
        if (!kept) return 1;
    }
    courier_set_handset(m, 1);
    if (!check("AT-SPH?", "\n1\r")) return 1;
    courier_set_handset(m, 0);
    if (!check("AT-SPH?", "\n0\r")) return 1;
    int16_t samples[80] = {};
    while (courier_voice_read(m, samples, 80)) {}
    samples[0] = 1000;
    if (courier_voice_rate(m) != 8000 || courier_voice_write(m, samples, 80) != 80) return 1;
    courier_run(m, 10000);
    return courier_voice_read(m, samples, 80) == 80 ? 0 : 1;
}
