// Send a Courier new firmware with AT~X! and XMODEM, as a terminal program does.
//   courier_update ROM DSP_ROM|- BAUD FILE.XMD|ROM [NEW_ROM]
// Fails unless the modem takes it, starts again, and has the file in its flash.
#include <algorithm>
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
static courier_t *m;
static double seconds;
// What the modem says, until it says `want` or that much time has gone.
static bool hear(const std::string &want, double limit, std::string *all = nullptr) {
    std::string text;
    for (const double end = seconds + limit; seconds < end;) {
        courier_run(m, 1000);
        seconds += 0.001;
        uint8_t b;
        while (courier_read(m, &b, 1)) {
            text += char(b);
            if (all) *all += char(b);
            if (text.size() >= want.size() && !text.compare(text.size() - want.size(), want.size(), want)) return true;
        }
    }
    std::fprintf(stderr, "waited for %s, heard: %s\n", want.c_str(), text.c_str());
    return false;
}
static void say(const std::string &s) { courier_write(m, reinterpret_cast<const uint8_t *>(s.data()), s.size()); }

// A block of an .XMD is scrambled with the last byte of the one before it, and
// the first with a byte of the header. The header has, scrambled with 4a: a
// name that also says which clock the board has, that byte, the
// checksum, where the firmware goes, and the countries and board numbers it is for.
constexpr uint8_t HEADER_KEY = 0x4a, FIRST_KEY = 0x55;
static std::vector<uint8_t> pack(std::vector<uint8_t> rom) {
    std::vector<uint8_t> file = {0xfd, 0xba, 0xf8, 0xb7, 0x92, uint8_t(courier_rom_model(rom.data(), rom.size()) == COURIER_MODEL_25MHZ ? 0xa6 : 0xa7), 0xf6, 0xf7,
                                 1, FIRST_KEY, rom[0x77fff], rom[0x77ffe], 0x80, 0, 0, 0, 4, 2, 0x00, 0xe2, 4, 2, 9, 12, 13};
    std::fill_n(rom.begin() + 0x77ffc, 4, uint8_t(0xff)); // for the loader to set
    uint8_t sum = 0;
    for (uint8_t b : file) sum = uint8_t(sum + b);
    file.push_back(sum);
    file.resize(128);
    for (uint8_t &b : file) b ^= HEADER_KEY;
    uint8_t key = FIRST_KEY;
    for (size_t i = 0; i < rom.size(); ++i) {
        file.push_back(rom[i] ^ key);
        if (i % 128 == 127) key = rom[i];
    }
    return file;
}
static std::vector<uint8_t> unpack(const std::vector<uint8_t> &file) {
    std::vector<uint8_t> rom(file.begin() + 128, file.end());
    uint8_t key = file[9] ^ HEADER_KEY;
    for (size_t i = 0; i < rom.size(); ++i) {
        rom[i] ^= key;
        if (i % 128 == 127) key = rom[i];
    }
    return rom;
}

int main(int argc, char **argv) {
    if (argc < 5) { std::fprintf(stderr, "usage: courier_update ROM DSP_ROM|- BAUD FILE.XMD|ROM [NEW_ROM]\n"); return 2; }
    const auto rom = load(argv[1]), dsp = load(argv[2]);
    auto file = load(argv[4]);
    if (file.size() == COURIER_ROM_SIZE) file = pack(file);
    m = courier_new(rom.data(), rom.size(), dsp.empty() ? nullptr : dsp.data(), dsp.size(), nullptr, COURIER_BOARD_EXTERNAL);
    if (!m || file.size() != 128 + COURIER_ROM_SIZE) { std::fprintf(stderr, "not a Courier ROM, or not its firmware file\n"); return 2; }
    courier_set_line(m, uint32_t(std::atoi(argv[3])), 8, 'N', 1);
    courier_set_signals(m, COURIER_DTR | COURIER_RTS);
    for (int i = 0; i < 8000; ++i) courier_run(m, 1000);
    say("AT\r");
    if (!hear("OK\r\n", 3)) return 1;
    for (int i = 0; i < 500; ++i) courier_run(m, 1000);
    say("AT~X!\r");
    if (!hear("(T)est >", 5)) return 1;
    say("Y");
    if (!hear("now.\r\n", 15) || !hear("C", 15)) return 1;
    for (size_t at = 0, block = 1; at < file.size(); at += 128, ++block) {
        std::string packet = {1, char(block), char(~block)};
        unsigned crc = 0;
        for (size_t i = at; i < at + 128; ++i) {
            packet += char(file[i]);
            crc ^= unsigned(file[i]) << 8;
            for (int bit = 0; bit < 8; ++bit) crc = (crc << 1 ^ (crc & 0x8000 ? 0x1021 : 0)) & 0xffff;
        }
        say(packet + char(crc >> 8) + char(crc));
        if (!hear("\x06", 20)) { std::fprintf(stderr, "block %zu of %zu\n", block, file.size() / 128); return 1; }
    }
    say("\x04");
    std::string end;
    if (!hear("\x06", 10) || !hear("Calculating CRC... OK", 60, &end) || !hear("OK", 60, &end)) return 1;
    std::printf("sent in %.0f s\n%s\n", seconds, end.c_str());
    for (int i = 0; i < 8000; ++i) courier_run(m, 1000);
    say("ATE1Q0V1\r");
    if (!hear("OK\r\n", 5)) return 1;
    for (int i = 0; i < 500; ++i) courier_run(m, 1000);
    say("ATI7\r");
    std::string about;
    if (!hear("OK\r\n", 5, &about)) return 1;
    std::puts(about.c_str());
    uint64_t changes;
    const uint8_t *now = courier_rom(m, &changes);
    if (!changes) { std::fprintf(stderr, "nothing was written\n"); return 1; }
    const auto image = unpack(file);
    size_t different = 0;
    // The loader sets the two words at 77ffc itself, and leaves alone what is
    // above them: two small blocks nothing uses, and its own.
    for (size_t i = 0; i < 0x77ffc; ++i)
        if (now[i] != image[i]) {
            if (!different++) std::printf("first difference at %zx: %02x, not %02x\n", i, now[i], image[i]);
        }
    std::printf("%zu bytes differ from the file\n", different);
    if (argc > 5) std::ofstream(argv[5], std::ios::binary).write(reinterpret_cast<const char *>(now), COURIER_ROM_SIZE);
    courier_free(m);
    return different != 0;
}
