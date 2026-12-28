// Two Megahertz TC110 cards and a telephone network: one dials, the other
// answers, and once they connect each sends the other a block of data.
//   megahertz_pair FLASH 3453B_DSP_ROM SECONDS BYTES [CALLER_INIT [ANSWERER_INIT [LOSS_DB]]]
#include "../src/megahertz.hpp"
#include "exchange.hpp"

#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iterator>
#include <memory>
#include <string>
#include <thread>
#include <vector>

using Card = courier_board::Megahertz;

static std::vector<uint16_t> load(const char *path, size_t size) {
    std::ifstream in(path, std::ios::binary);
    const std::vector<uint8_t> bytes((std::istreambuf_iterator<char>(in)), {});
    std::vector<uint16_t> words(size, 0xffff);
    for (size_t i = 0; i + 1 < bytes.size() && i / 2 < size; i += 2) words[i / 2] = uint16_t(bytes[i] | bytes[i + 1] << 8);
    return words;
}

struct End {
    std::unique_ptr<Card> card;
    const char *name = "";
    std::string text, received, to_send, stopped;
    size_t sent = 0;
    int16_t out[8]{}, in[8]{};
    uint64_t now = 0;
    bool online = false;

    void say(const std::string &s) { for (char c : s + "\r") card->from_host.push_back(uint8_t(c)); }
    void run() {
        card->line_in.insert(card->line_in.end(), in, in + 8);
        try {
            if (stopped.empty()) card->advance(now += Card::CLOCK_HZ / 1000);
        } catch (const std::exception &e) {
            stopped = e.what();
        }
        for (int16_t &s : out) {
            s = 0;
            if (!card->line_out.empty()) { s = card->line_out.front(); card->line_out.pop_front(); }
        }
    }
    void listen(double at) {
        for (; !card->to_host.empty(); card->to_host.pop_front()) {
            const uint8_t b = card->to_host.front();
            // The newline that ends CONNECT is still to come when it goes online.
            if (online) { if (b != '\n' || sent || !received.empty()) received += char(b); continue; }
            const char c = char(b & 0x7f);
            if (c >= ' ') { text += c; continue; }
            if (text.empty()) continue;
            std::printf("%7.3f  %s: %s\n", at, name, text.c_str());
            if (c == '\r' && text.rfind("CONNECT", 0) == 0) online = true;
            text.clear();
        }
    }
};

int main(int argc, char **argv) {
    if (argc < 5) {
        std::fprintf(stderr, "usage: megahertz_pair FLASH 3453B_DSP_ROM SECONDS BYTES [CALLER_INIT [ANSWERER_INIT [LOSS_DB]]]\n");
        return 2;
    }
    std::setvbuf(stdout, nullptr, _IOLBF, 0);
    const auto flash = load(argv[1], Card::PAGE * Card::PAGES), rom = load(argv[2], 0x1000);
    End a, b;
    a.name = "caller  ";
    b.name = "answerer";
    for (End *e : {&a, &b}) {
        e->card = std::make_unique<Card>(flash, rom);
        uint32_t x = e == &a ? 12345 : 67890;
        for (int i = 0; i < std::atoi(argv[4]); ++i) { x = x * 1103515245 + 12345; e->to_send += char(x >> 16); }
    }
    const double gain = std::pow(10, -(argc > 7 ? std::atof(argv[7]) : 3) / 20);
    Exchange exchange;
    exchange.outcome = Exchange::RING;
    bool up = false;
    double connected = 0, finished = 0, rate[2]{};
    const int length = std::atoi(argv[3]) * 1000;
    for (int ms = -2000; ms < length; ++ms) {
        const double now = ms / 1000.0;
        if (ms == -1500) for (End *e : {&a, &b}) { e->card->set_speed(115200); e->card->set_lines(true, true); }
        if (ms == -1000) { if (argc > 5) a.say(argv[5]); if (argc > 6) b.say(argv[6]); }
        if (ms == 0) a.say("ATDT5551234");
        std::thread other([&] { b.run(); });
        a.run();
        other.join();
        a.listen(now);
        b.listen(now);
        const bool a_up = a.card->off_hook(), b_up = b.card->off_hook();
        if (!up && a_up && exchange.dialed.size() >= 7) {
            if (b_up) { up = true; std::printf("%7.3f  the exchange joins them\n", now); }
            else if (ms % 3000 == 0) b.say("ATA");
        }
        for (int i = 0; i < 8; ++i) {
            const int16_t tone = exchange.step(a_up, a.out[i]);
            a.in[i] = up ? int16_t(b.out[i] * gain) : tone;
            b.in[i] = up ? int16_t(a.out[i] * gain) : int16_t(0);
        }
        int n = 0;
        for (End *e : {&a, &b}) {
            const double hz = e->card->sample_rate();
            if (hz != rate[n]) std::printf("%7.3f  %s: codec at %.1f Hz\n", now, e->name, hz);
            rate[n++] = hz;
            if (!e->stopped.empty()) { std::printf("%7.3f  %s stopped: %s\n", now, e->name, e->stopped.c_str()); ms = length; }
        }
        if (a.online && b.online) {
            if (!connected) connected = now;
            if (now > connected + 1)
                for (End *e : {&a, &b})
                    while (e->sent < e->to_send.size() && e->card->from_host.size() < 16 && e->card->clear_to_send())
                        e->card->from_host.push_back(uint8_t(e->to_send[e->sent++]));
            if (a.received.size() >= b.to_send.size() && b.received.size() >= a.to_send.size()) { finished = now; break; }
        }
        if (up && !a_up && !b_up) break;
    }
    int bad = 0;
    for (const auto &pair : {std::pair<End *, End *>{&a, &b}, {&b, &a}}) {
        const bool same = pair.second->received == pair.first->to_send;
        bad += !same;
        std::printf("%s sent %zu bytes, %zu arrived%s\n", pair.first->name, pair.first->sent, pair.second->received.size(), same ? ", all correct" : ", WRONG");
    }
    if (finished) std::printf("the data took %.1f s\n", finished - connected - 1);
    return bad || !connected;
}
