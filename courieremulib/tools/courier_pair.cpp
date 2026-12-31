// Two Couriers and a telephone network: one dials, the other answers, and once
// they connect each sends the other a block of data.
//   courier_pair ROM[,ANSWERER_ROM] DSP_ROM[,ANSWERER_DSP_ROM] SETTINGS|- SECONDS BYTES RECORDING|- [CALLER_INIT [ANSWERER_INIT [LOSS_DB [CABLE]]]]
// CABLE, one of COURIER_CABLE_*, puts the caller on a cellular telephone. The recording is what the caller's speaker plays.
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iterator>
#include <string>
#include <thread>
#include <vector>

#include "courieremulib.h"
#include "exchange.hpp"

static std::vector<uint8_t> load(const char *path) {
    std::ifstream f(path, std::ios::binary);
    return {std::istreambuf_iterator<char>(f), {}};
}

struct End {
    courier_t *modem = nullptr;
    const char *name = "";
    std::string text, received, connect, to_send;
    size_t sent = 0;
    double baud = 115200, room = 0;
    int16_t out[8]{}, in[8]{};
    bool online = false;

    void say(const std::string &s) { courier_write(modem, reinterpret_cast<const uint8_t *>((s + "\r").data()), s.size() + 1); }
    void run() {
        courier_line_write(modem, in, 8);
        courier_run(modem, 1000);
        courier_line_read(modem, out, 8);
    }
    void listen(double now) {
        uint8_t b[256];
        for (size_t n; (n = courier_read(modem, b, sizeof b));) for (size_t i = 0; i < n; ++i) {
            if (online) { received += char(b[i]); continue; }
            const char c = char(b[i] & 0x7f);
            if (c >= ' ') { text += c; continue; }
            if (text.empty()) continue;
            std::printf("%7.3f  %s: %s\n", now, name, text.c_str());
            if (c == '\r' && text.rfind("CONNECT", 0) == 0) { connect = text; online = true; }
            text.clear();
        }
        // The newline that ends CONNECT is still to come when it goes online.
        if (online && !received.empty() && received[0] == '\n' && sent == 0) received.erase(0, 1);
    }
};

int main(int argc, char **argv) {
    if (argc < 7) { std::fprintf(stderr, "usage: courier_pair ROM[,ANSWERER_ROM] DSP_ROM SETTINGS|- SECONDS BYTES RECORDING|- [CALLER_INIT [ANSWERER_INIT [LOSS_DB [CABLE]]]]\n"); return 2; }
    const auto one_or_two = [](const std::string &names) {
        const size_t comma = names.find(',');
        const auto first = load(names.substr(0, comma).c_str());
        return std::pair(first, comma == std::string::npos ? first : load(names.substr(comma + 1).c_str()));
    };
    const auto roms = one_or_two(argv[1]), dsps = one_or_two(argv[2]);
    const auto settings = load(argv[3]);
    End a, b;
    a.name = "caller  ";
    b.name = "answerer";
    for (End *e : {&a, &b}) {
        const auto &rom = e == &a ? roms.first : roms.second, &dsp = e == &a ? dsps.first : dsps.second;
        e->modem = courier_new(rom.data(), rom.size(), dsp.data(), dsp.size(),
                               settings.size() == courier_settings_size(courier_rom_model(rom.data(), rom.size())) ? settings.data() : nullptr, COURIER_BOARD_INTERNAL);
        if (!e->modem) { std::fprintf(stderr, "not a Courier's ROMs\n"); return 2; }
        if (courier_rom_model(rom.data(), rom.size()) == COURIER_MODEL_HST) e->baud = 38400;
        courier_set_line(e->modem, uint32_t(e->baud), 8, 'N', 1);
        courier_set_signals(e->modem, COURIER_DTR | COURIER_RTS);
        uint32_t x = e == &a ? 12345 : 67890;
        for (int i = 0; i < std::atoi(argv[5]); ++i) { x = x * 1103515245 + 12345; e->to_send += char(x >> 16); }
    }
    const double gain = std::pow(10, -(argc > 9 ? std::atof(argv[9]) : 3) / 20);
    const auto began = std::chrono::steady_clock::now();
    std::vector<int16_t> tape;
    Exchange exchange;
    exchange.outcome = Exchange::RING;
    const int cable = argc > 10 ? std::atoi(argv[10]) : COURIER_CABLE_NONE;
    if (courier_set_cable(a.modem, cable)) { std::fprintf(stderr, "no socket for that cable\n"); return 2; }
    bool up = false;
    double connected = 0, finished = 0;
    const int length = std::atoi(argv[4]) * 1000;
    int ms = -7000;
    for (; ms < length; ++ms) {
        const double now = ms / 1000.0;
        if (ms == -1000) { if (argc > 7) a.say(argv[7]); if (argc > 8) b.say(argv[8]); }
        if (ms == 0) a.say("ATDT5551234");
        std::thread other([&] { b.run(); });
        a.run();
        other.join();
        a.listen(now);
        b.listen(now);
        const bool a_up = courier_off_hook(a.modem) || (cable && ms >= 0), b_up = courier_off_hook(b.modem);
        const bool called = a_up && exchange.dialed.size() >= 7 && !up;
        // The answerer is rung while the caller hears ringing.
        courier_set_ring(b.modem, called && (ms % 6000) < 2000);
        if (called && b_up) { up = true; std::printf("%7.3f  the exchange joins them\n", now); }
        if (called && !b_up && ms % 6000 == 0) b.say("ATA");
        for (int i = 0; i < 8; ++i) {
            const int16_t tone = exchange.step(a_up, a.out[i]);
            a.in[i] = up ? int16_t(b.out[i] * gain) : tone;
            b.in[i] = up ? int16_t(a.out[i] * gain) : int16_t(0);
        }
        int16_t heard[8];
        const size_t count = courier_speaker_read(a.modem, heard, 8);
        tape.insert(tape.end(), heard, heard + count);
        if (a.online && b.online) {
            if (!connected) connected = now;
            // No faster than the port, or what waits in it goes on after CTS has fallen.
            if (now > connected + 1) for (End *e : {&a, &b}) if (e->sent < e->to_send.size() && (courier_lamps(e->modem) & COURIER_LAMP_CS)) {
                e->room = std::min(8.0, e->room + e->baud / 10000);
                const size_t n = courier_write(e->modem, reinterpret_cast<const uint8_t *>(e->to_send.data()) + e->sent,
                                               std::min(e->to_send.size() - e->sent, size_t(e->room)));
                e->sent += n;
                e->room -= double(n);
            }
            if (a.received.size() >= b.to_send.size() && b.received.size() >= a.to_send.size()) { finished = now; break; }
        }
        if (up && !a_up && !b_up) break;
    }
    if (argc > 6 && std::string(argv[6]) != "-") {
        std::ofstream f(argv[6], std::ios::binary);
        const auto number = [&](uint32_t v, int n) { while (n--) { f.put(char(v)); v >>= 8; } };
        const uint32_t bytes = uint32_t(tape.size() * 2);
        f << "RIFF"; number(36 + bytes, 4); f << "WAVEfmt "; number(16, 4); number(1, 2); number(1, 2);
        number(8000, 4); number(16000, 4); number(2, 2); number(16, 2); f << "data"; number(bytes, 4);
        for (int16_t s : tape) number(uint16_t(s), 2);
    }
    int bad = 0;
    for (const auto &pair : {std::pair<End *, End *>{&a, &b}, {&b, &a}}) {
        const bool same = pair.second->received == pair.first->to_send;
        bad += !same;
        std::printf("%s sent %zu bytes, %zu arrived%s\n", pair.first->name, pair.first->sent, pair.second->received.size(), same ? ", all correct" : ", WRONG");
    }
    if (finished) std::printf("the data took %.1f s\n", finished - connected - 1);
    std::printf("%.1f s of telephone call in %.1f s\n", ms / 1000.0 + 7, std::chrono::duration<double>(std::chrono::steady_clock::now() - began).count());
    // The cards and the external Sportsters have no such lamp.
    for (const auto &end : {std::pair(&a, &roms.first), std::pair(&b, &roms.second)}) {
        const int model = courier_rom_model(end.second->data(), end.second->size());
        if (!connected || model == COURIER_MODEL_MEGAHERTZ || model == COURIER_MODEL_XJ1560 ||
            model == COURIER_MODEL_IMODEM || model == COURIER_MODEL_SPORTSTER || model == COURIER_MODEL_SPORTSTER_VOICE) continue;
        const std::string &said = end.first->connect; // plain CONNECT is 300
        const bool fast = said.size() > 8 && std::atoi(said.c_str() + 8) >= 4800;
        if (fast != !!(courier_lamps(end.first->modem) & COURIER_LAMP_HS)) { ++bad; std::printf("%s HS is %s\n", end.first->name, fast ? "out" : "lit"); }
    }
    courier_free(a.modem);
    courier_free(b.modem);
    return bad || !connected;
}
