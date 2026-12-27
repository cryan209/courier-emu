// An I-modem and another modem, and the network between: one calls the other, and
// once they connect each sends the other a block of data. The other is an I-modem
// too, or a Courier on a telephone line, which the network makes mu-law of.
//   courier_isdn ROM[,ANSWERER_ROM] DSP_ROM[,ANSWERER_DSP_ROM] SECONDS BYTES [CALLER_INIT [ANSWERER_INIT]]
#include <algorithm>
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

static std::vector<uint8_t> load(const std::string &path) {
    std::ifstream f(path, std::ios::binary);
    return {std::istreambuf_iterator<char>(f), {}};
}

static uint8_t to_mu_law(double x) {
    int v = int(std::lround(std::clamp(x, -32635.0, 32635.0)));
    const int sign = v < 0 ? 0x80 : 0;
    v = std::abs(v) + 132;
    int segment = 7;
    while (segment && !(v & 0x80 << segment)) --segment;
    return uint8_t(~(sign | segment << 4 | (v >> (segment + 3) & 15)));
}
static int from_mu_law(uint8_t u) {
    u = uint8_t(~u);
    const int v = (((u & 15) << 3) + 132) << (u >> 4 & 7);
    return u & 0x80 ? 132 - v : v - 132;
}
static const double LINE_TO_MU_LAW = std::pow(10, 5.54 / 20);

struct End {
    courier_t *modem = nullptr;
    const char *name = "";
    bool isdn = false, online = false, up = false;
    std::string text, received, to_send;
    size_t sent = 0;
    int state = COURIER_CALL_NONE;
    uint8_t in[8], out[8];
    int16_t line_in[8]{}, line_out[8]{};
    Exchange exchange;

    void say(const std::string &s) { courier_write(modem, reinterpret_cast<const uint8_t *>((s + "\r").data()), s.size() + 1); }
    // A millisecond. `through` is that the network has joined the two.
    void run(bool through) {
        std::fill(out, out + 8, uint8_t(0xff));
        if (isdn) {
            if (through) courier_isdn_write(modem, in, 8);
            courier_run(modem, 1000);
            if (through) courier_isdn_read(modem, out, 8);
            return;
        }
        if (through) for (int i = 0; i < 8; ++i) line_in[i] = int16_t(std::lround(from_mu_law(in[i]) / LINE_TO_MU_LAW));
        courier_line_write(modem, line_in, 8);
        courier_run(modem, 1000);
        courier_line_read(modem, line_out, 8);
        for (int i = 0; i < 8; ++i) {
            line_in[i] = exchange.step(up, line_out[i]);
            out[i] = to_mu_law(line_out[i] * LINE_TO_MU_LAW);
        }
    }
    void listen(double now) {
        uint8_t b[256];
        for (size_t n; (n = courier_read(modem, b, sizeof b));) for (size_t i = 0; i < n; ++i) {
            if (online) { received += char(b[i]); continue; }
            const char c = char(b[i] & 0x7f);
            if (c >= ' ') { text += c; continue; }
            if (text.empty()) continue;
            std::printf("%7.3f  %s: %s\n", now, name, text.c_str());
            if (c == '\r' && text.rfind("CONNECT", 0) == 0) online = true;
            text.clear();
        }
        // The newline that ends CONNECT is still to come when it goes online.
        if (online && !received.empty() && received[0] == '\n' && !sent) received.erase(0, 1);
    }
};

int main(int argc, char **argv) {
    if (argc < 5) { std::fprintf(stderr, "usage: courier_isdn ROM[,ANSWERER_ROM] DSP_ROM[,ANSWERER_DSP_ROM] SECONDS BYTES [CALLER_INIT [ANSWERER_INIT]]\n"); return 2; }
    End a, b;
    a.name = "caller  ";
    b.name = "answerer";
    for (End *e : {&a, &b}) {
        const auto file = [&](const std::string &names) {
            const size_t comma = names.find(',');
            return load(e == &a || comma == std::string::npos ? names.substr(0, comma) : names.substr(comma + 1));
        };
        const auto rom = file(argv[1]), dsp = file(argv[2]);
        e->modem = courier_new(rom.data(), rom.size(), dsp.data(), dsp.size(), nullptr, COURIER_BOARD_EXTERNAL);
        if (!e->modem) { std::fprintf(stderr, "not a Courier's ROMs\n"); return 2; }
        e->isdn = courier_rom_model(rom.data(), rom.size()) == COURIER_MODEL_IMODEM;
        e->exchange.outcome = Exchange::RING;
        courier_set_line(e->modem, 115200, 8, 'N', 1);
        courier_set_signals(e->modem, COURIER_DTR | COURIER_RTS);
        std::fill(e->in, e->in + 8, uint8_t(0xff));
        uint32_t x = e == &a ? 12345 : 67890;
        for (int i = 0; i < std::atoi(argv[4]); ++i) { x = x * 1103515245 + 12345; e->to_send += char(x >> 16); }
    }
    if (!a.isdn && !b.isdn) { std::fprintf(stderr, "neither is an I-modem: use courier_pair\n"); return 2; }

    bool called = false, joined = false;
    double connected = 0, finished = 0, paused = 0;
    size_t held = 0, late = 0;
    const int length = std::atoi(argv[3]) * 1000;
    int ms = -7000;
    for (; ms < length; ++ms) {
        const double now = ms / 1000.0;
        if (ms == -3500) { if (argc > 5) a.say(argv[5]); if (argc > 6) b.say(argv[6]); }
        if (ms == -1500) b.say("ATS0=1");
        if (ms == 0) a.say("ATDT5551234");
        std::thread other([&] { b.run(joined); });
        a.run(joined);
        other.join();
        a.listen(now);
        b.listen(now);
        std::copy(a.out, a.out + 8, b.in);
        std::copy(b.out, b.out + 8, a.in);

        courier_isdn_call_t call{};
        for (End *e : {&a, &b}) {
            const int state = courier_isdn_call(e->modem, &call);
            if (state != e->state) std::printf("%7.3f  %s: call %d, cause %u\n", now, e->name, state, call.cause);
            e->state = state;
            e->up = e->isdn ? state == COURIER_CALL_ACTIVE : courier_off_hook(e->modem);
        }
        courier_isdn_call(a.modem, &call);
        if (!a.isdn) call.bearer = COURIER_BEARER_AUDIO;
        const bool dialled = a.isdn ? a.state == COURIER_CALL_DIALLED : a.up && a.exchange.dialed == "5551234";
        // What the called is told, and rung for as long as the caller waits.
        if (dialled && !called) {
            called = true;
            std::printf("%7.3f  the network calls %s\n", now, a.isdn ? call.number : a.exchange.dialed.c_str());
            call.number[0] = 0; // the modem has not been given one
            if (b.isdn && courier_isdn_offer(b.modem, "5550000", &call)) std::printf("%7.3f  it cannot\n", now);
        }
        if (!b.isdn) courier_set_ring(b.modem, called && !joined && (ms % 6000) < 2000);
        if (called && b.up && a.isdn && a.state == COURIER_CALL_DIALLED) courier_isdn_answer(a.modem);
        if (called && !joined && a.up && b.up) { joined = true; std::printf("%7.3f  the network joins them\n", now); }
        if (joined && (!a.up || !b.up)) for (End *e : {&a, &b}) courier_isdn_clear(e->modem, 16);
        if (joined && !a.up && !b.up) break;

        if (a.online && b.online) {
            if (!connected) connected = now;
            if (now > connected + 1) for (End *e : {&a, &b}) if (e->sent < e->to_send.size() && (courier_status(e->modem) & COURIER_CTS))
                e->sent += courier_write(e->modem, reinterpret_cast<const uint8_t *>(e->to_send.data()) + e->sent,
                                         std::min<size_t>(e->to_send.size() - e->sent, 8));
            // The caller's computer is busy for a second, half way.
            if (!paused && a.received.size() >= b.to_send.size() / 2) { paused = now; courier_set_signals(a.modem, COURIER_DTR); }
            if (paused && now < paused + 1) {
                if (now < paused + 0.1) held = a.received.size();
                late = a.received.size() - held;
            } else if (paused) courier_set_signals(a.modem, COURIER_DTR | COURIER_RTS);
            if (a.received.size() >= b.to_send.size() && b.received.size() >= a.to_send.size()) { finished = now; break; }
        }
    }
    int bad = 0;
    if (late) { ++bad; std::printf("%zu bytes came while RTS was off\n", late); }
    for (const auto &pair : {std::pair<End *, End *>{&a, &b}, {&b, &a}}) {
        const bool same = pair.second->received == pair.first->to_send;
        bad += !same;
        std::printf("%s sent %zu bytes, %zu arrived%s\n", pair.first->name, pair.first->sent, pair.second->received.size(), same ? ", all correct" : ", WRONG");
    }
    if (finished) std::printf("the data took %.1f s\n", finished - connected - 1);
    courier_free(a.modem);
    courier_free(b.modem);
    return bad || !connected;
}
