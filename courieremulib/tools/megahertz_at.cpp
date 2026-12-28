// Commands to the Megahertz TC110 card's firmware, and what it answers.
//   megahertz_at FLASH [-s BPS] AT...
#include "../src/megahertz.hpp"

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iterator>
#include <memory>
#include <string>
#include <vector>

int main(int argc, char **argv) {
    int first = 2;
    unsigned bps = 115200;
    if (argc > 3 && !std::strcmp(argv[2], "-s")) { bps = unsigned(std::atoi(argv[3])); first = 4; }
    if (argc <= first || !bps) {
        std::fprintf(stderr, "usage: megahertz_at FLASH [-s BPS] AT...\n");
        return 2;
    }
    std::ifstream in(argv[1], std::ios::binary);
    std::vector<uint8_t> bytes((std::istreambuf_iterator<char>(in)), {});
    std::vector<uint16_t> words(0x40000, 0xffff);
    for (size_t i = 0; i + 1 < bytes.size() && i / 2 < words.size(); i += 2) words[i / 2] = uint16_t(bytes[i] | bytes[i + 1] << 8);
    // It starts with `mar *, ar1` and `ldp #0`, then sets its wait states.
    if (bytes.size() > 0x80000 || words[0] != 0x8b89 || words[1] != 0xbc00 || words[2] != 0xae2a) {
        std::fprintf(stderr, "%s: not the card's flash\n", argv[1]);
        return 2;
    }
    using Card = courier_board::Megahertz;
    const auto card = std::make_unique<Card>(std::move(words));
    uint64_t now = 0;
    // Until a result code, or `limit` milliseconds with nothing said.
    const auto run = [&](unsigned limit, bool result) {
        std::string reply;
        for (unsigned ms = 0; ms < limit; ++ms) {
            card->advance(now += Card::CLOCK_HZ / 1000);
            while (!card->to_host.empty()) {
                reply += char(card->to_host.front());
                ms = 0;
                card->to_host.pop_front();
            }
            if (result && reply.size() > 3 && !reply.compare(reply.size() - 2, 2, "\r\n")
                && (reply.find("\nOK\r") != std::string::npos || reply.find("\nERROR\r") != std::string::npos)) break;
        }
        return reply;
    };
    int failed = 0;
    try {
        run(500, false);
        card->set_speed(bps);
        card->set_lines(true, true);
        run(200, false);
        for (int i = first; i < argc; ++i) {
            for (const char *c = argv[i]; *c; ++c) card->from_host.push_back(uint8_t(*c));
            card->from_host.push_back('\r');
            const std::string reply = run(5000, true);
            run(200, false); // it misses what comes right behind a result code
            std::fwrite(reply.data(), 1, reply.size(), stdout);
            if (reply.find("\nOK\r") == std::string::npos) {
                ++failed;
                std::printf("[%s: no OK]\n", argv[i]);
            }
        }
    } catch (const std::exception &e) {
        std::printf("stopped: %s\n", e.what());
        failed = 1;
    }
    const auto &core = card->core();
    const auto map = core.memory_map();
    std::fprintf(stderr, "%.3f s, pc %u:%04x, codec %.1f Hz, fetches from the missing mask ROM %llu\n",
                 double(now) / Card::CLOCK_HZ, card->page(), core.program_counter(),
                 double(core.codec_sample_rate_millihz()) / 1000 * Card::CLOCK_HZ / 40'320'000,
                 (unsigned long long)map.rom_holes);
    return failed != 0;
}
