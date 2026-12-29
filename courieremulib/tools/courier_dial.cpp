// Put a Courier on a make-believe telephone line, give it one command, and
// record the line and the speaker.
//   courier_dial ROM DSP_ROM SETTINGS|- COMMAND SECONDS OUTPUT [busy|ring|incoming]
// OUTPUT-line.wav has the modem on the left and the exchange on the right.
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

#include "courieremulib.h"
#include "exchange.hpp"

static std::vector<uint8_t> load(const char *path) {
    std::ifstream f(path, std::ios::binary);
    return {std::istreambuf_iterator<char>(f), {}};
}
static void save(const std::string &path, const std::vector<int16_t> &pcm, int channels) {
    std::ofstream f(path, std::ios::binary);
    const auto number = [&](uint32_t v, int n) { while (n--) { f.put(char(v)); v >>= 8; } };
    const uint32_t bytes = uint32_t(pcm.size() * 2);
    f << "RIFF"; number(36 + bytes, 4); f << "WAVEfmt "; number(16, 4); number(1, 2); number(uint32_t(channels), 2);
    number(COURIER_LINE_RATE, 4); number(uint32_t(COURIER_LINE_RATE * 2 * channels), 4); number(uint32_t(2 * channels), 2); number(16, 2);
    f << "data"; number(bytes, 4);
    for (int16_t s : pcm) number(uint16_t(s), 2);
}

int main(int argc, char **argv) {
    if (argc < 7) { std::fprintf(stderr, "usage: courier_dial ROM DSP_ROM SETTINGS|- COMMAND SECONDS OUTPUT [busy|ring|incoming]\n"); return 2; }
    const auto rom = load(argv[1]), dsp = load(argv[2]), settings = load(argv[3]);
    courier_t *m = courier_new(rom.data(), rom.size(), dsp.data(), dsp.size(),
                               settings.size() == courier_settings_size(courier_rom_model(rom.data(), rom.size())) ? settings.data() : nullptr, COURIER_BOARD_INTERNAL);
    if (!m) { std::fprintf(stderr, "not a Courier's ROMs\n"); return 2; }
    const std::string mode = argc > 7 ? argv[7] : "busy";
    Exchange exchange;
    exchange.outcome = mode == "ring" ? Exchange::RING : Exchange::BUSY;
    courier_set_line(m, courier_rom_model(rom.data(), rom.size()) == COURIER_MODEL_HST ? 38400 : 115200, 8, 'N', 1);
    courier_set_signals(m, COURIER_DTR | COURIER_RTS);

    std::vector<int16_t> line, speaker;
    int16_t back[8]{};
    bool hook = false;
    const int length = int(std::atof(argv[5]) * 1000);
    for (int ms = -7000; ms < length; ++ms) {
        if (ms == 0) {
            const std::string command = std::string(argv[4]) + "\r";
            courier_write(m, reinterpret_cast<const uint8_t *>(command.data()), command.size());
            exchange.ringing = mode == "incoming";
        }
        courier_set_ring(m, exchange.ring_voltage());
        courier_line_write(m, back, 8);
        courier_run(m, 1000);
        int16_t sent[8]{}, heard[8]{};
        courier_line_read(m, sent, 8);
        courier_speaker_read(m, heard, 8);
        for (int i = 0; i < 8; ++i) {
            back[i] = exchange.step(courier_off_hook(m), sent[i]);
            if (ms < 0) continue;
            line.push_back(sent[i]);
            line.push_back(back[i]);
            speaker.push_back(heard[i]);
        }
        if (hook != bool(courier_off_hook(m))) {
            hook = !hook;
            std::printf("%7.3f  %s hook, lamps %02x\n", ms / 1000.0, hook ? "off" : "on", courier_lamps(m));
        }
        static std::string text, digits;
        uint8_t b[64];
        for (size_t n; (n = courier_read(m, b, sizeof b));) for (size_t i = 0; i < n; ++i) {
            const char c = char(b[i] & 0x7f);
            if (c >= ' ') text += c;
            else if (!text.empty()) { std::printf("%7.3f  modem: %s\n", ms / 1000.0, text.c_str()); text.clear(); }
        }
        if (exchange.dialed.size() > digits.size()) std::printf("%7.3f  heard %c\n", ms / 1000.0, exchange.dialed.back());
        digits = exchange.dialed;
    }
    save(std::string(argv[6]) + "-line.wav", line, 2);
    save(std::string(argv[6]) + "-speaker.wav", speaker, 1);
    courier_free(m);
}
