// Sends an I-modem its firmware with AT~X! and XMODEM, as a terminal program does with
// USRobotics' .xmp file: all of it, or as far as a block where the sender gives up.
//   imodem_update ROM DSP_ROM BAUD [BLOCKS]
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
static void wait(int ms) { while (ms--) courier_run(m, 1000); }
static void say(const std::string &s) { courier_write(m, reinterpret_cast<const uint8_t *>(s.data()), s.size()); }
// Until it says `want`, for so many ms at most.
static bool hear(const std::string &want, int ms) {
    std::string text;
    while (ms--) {
        courier_run(m, 1000);
        for (uint8_t b; courier_read(m, &b, 1);) {
            text += char(b);
            if (text.size() >= want.size() && !text.compare(text.size() - want.size(), want.size(), want)) return true;
        }
    }
    std::printf("waited for %s, heard: %s\n", want.c_str(), text.c_str());
    return false;
}
static courier_t *start(const std::vector<uint8_t> &rom, const std::vector<uint8_t> &dsp, int baud) {
    courier_t *modem = courier_new(rom.data(), rom.size(), dsp.data(), dsp.size(), nullptr, COURIER_BOARD_EXTERNAL);
    if (!modem) { std::printf("not an I-modem's ROMs\n"); std::exit(2); }
    courier_set_line(modem, uint32_t(baud), 8, 'N', 1);
    courier_set_signals(modem, COURIER_DTR | COURIER_RTS);
    return modem;
}

int main(int argc, char **argv) {
    if (argc < 4) { std::fprintf(stderr, "usage: imodem_update ROM DSP_ROM BAUD [BLOCKS]\n"); return 2; }
    const auto rom = load(argv[1]), dsp = load(argv[2]);
    if (!courier_rom_whole(rom.data(), rom.size())) { std::printf("the ROM is not whole\n"); return 1; }
    // What it has before differs in both flash chips, in a gap and in a text.
    auto old = rom;
    static const char text[] = "CRC incorrect";
    const auto at = std::search(old.begin(), old.end(), text, text + sizeof text - 1);
    if (at == old.end()) { std::printf("unknown firmware\n"); return 2; }
    old[0x200] = 0;
    *at = 'c';
    if (courier_rom_whole(old.data(), old.size())) { std::printf("a changed ROM is whole\n"); return 1; }

    std::vector<uint8_t> file = {'U', 'S', 'R', ' ', 'X', 'M', 'P', 0, 1, 0x0f, 0xb9, 0x26, 0x40, 0, 0, 0, 0x28};
    file.resize(128);
    for (uint8_t b : rom) file.push_back(b ^ 0x45);
    const size_t all = file.size() / 128, blocks = argc > 4 ? size_t(std::atoi(argv[4])) : all;

    m = start(old, dsp, std::atoi(argv[3]));
    wait(8000);
    say("AT\r");
    if (!hear("OK\r\n", 3000)) return 1;
    wait(200);
    say("AT~X!\r");
    if (!hear("(T)est >", 5000)) return 1;
    wait(200); // it does not hear a key in the first few ms
    say("Y");
    if (!hear("now.\r\n", 5000) || !hear("C", 15000)) return 1;
    for (size_t block = 1; block <= blocks; ++block) {
        std::string packet = {1, char(block), char(~block)};
        unsigned crc = 0;
        for (size_t i = (block - 1) * 128; i < block * 128; ++i) {
            packet += char(file[i]);
            crc ^= unsigned(file[i]) << 8;
            for (int bit = 0; bit < 8; ++bit) crc = (crc << 1 ^ (crc & 0x8000 ? 0x1021 : 0)) & 0xffff;
        }
        packet += {char(crc >> 8), char(crc)};
        if (block % 500 == 3) { // one with an error is asked for again
            std::string bad = packet;
            bad[50] ^= 4;
            if (block < 2000) { say(bad); if (!hear("\x15", 20000)) return 1; }
        }
        say(packet);
        if (!hear("\x06", 20000)) { std::printf("block %zu of %zu\n", block, all); return 1; }
    }
    uint64_t changes;
    if (blocks < all) {
        wait(1000);
        const uint8_t *now = courier_rom(m, &changes);
        const bool whole = courier_rom_whole(now, rom.size());
        std::printf("broken off, %llu changes, %s\n", (unsigned long long) changes, whole ? "but whole" : "not whole");
        return !changes || whole;
    }
    say("\x04");
    if (!hear("Calculating CRC... OK", 60000) || !hear("Resetting modem...", 10000)) return 1;
    wait(10000);
    const uint8_t *now = courier_rom(m, &changes);
    const std::vector<uint8_t> flash(now, now + rom.size());
    if (flash != rom || !courier_rom_whole(flash.data(), flash.size())) { std::printf("the flash is not what was sent\n"); return 1; }
    courier_free(m);
    m = start(flash, dsp, 115200); // switched off and on
    wait(8000);
    say("ATI7\r");
    if (!hear("992332", 5000)) return 1;
    std::printf("updated\n");
    courier_free(m);
    return 0;
}
