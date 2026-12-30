// Boot the Vi, query the supervisor and exercise the separate voice codec.
#include "courieremulib.h"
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
