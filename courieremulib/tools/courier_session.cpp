// Two Couriers on a telephone exchange and a script of what is typed at each,
// for what needs a conversation: remote access, dial security, dialling back.
//   courier_session ROM[,B_ROM] DSP_ROM SCRIPT [SOUND]
// SOUND gets what the two send, A left and B right: 16 bits, 8000 Hz, without a header.
// A is 5550101 and B 5550102. Each line of the script is an end, what to do and a text:
//   A>text    type it and a carriage return        A.text   type it alone
//   A<text    wait for it, in what came after the last text waited for, 60 s at most
//   A!text    it must not have come since then     =2.5     let so many seconds pass
//   Aoffhook, Aonhook    wait for that, 60 s at most
//   Aswitches 061    start again with these option switches closed, a mask in hexadecimal
//   Adtroff, Adtron  what the computer does with DTR
//   Aname text       whose telephone it is, for Caller ID
//   russian 1        a Russian exchange, which says who calls when it is asked, and this
//                    as the category of the subscriber
//   leased           from here on a pair of wires joins them, with no exchange
//   cut 3            that is dead for so many seconds
//   power            both are switched off and on together
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iostream>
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

struct End {
    courier_t *modem = nullptr;
    std::string number, text, name;
    int rung = 0; // milliseconds of being called
    std::vector<int16_t> id; // what the exchange says of the caller
    courier_board::RussianRequest request;
    int asked = 0;
    size_t told = 0;
    size_t read = 0; // of the text, by the script
    bool up = false; // on a leased line
    Exchange exchange;
    int16_t out[8]{}, in[8]{};

    void run() {
        courier_line_write(modem, in, 8);
        courier_run(modem, 1000);
        courier_line_read(modem, out, 8);
        uint8_t b[256];
        for (size_t n; (n = courier_read(modem, b, sizeof b));) for (size_t i = 0; i < n; ++i) text += char(b[i] & 0x7f);
    }
};

struct Line {
    End a, b;
    bool joined = false, leased = false;
    double now = 0, dead = 0;
    char category = 0; // on a Russian exchange
    std::ofstream sound;

    // A thousandth of a second.
    void step() {
        std::thread other([&] { b.run(); });
        a.run();
        other.join();
        now += 0.001;
        for (int i = 0; sound.is_open() && i < 8; ++i) {
            const int16_t both[] = {a.out[i], b.out[i]};
            sound.write(reinterpret_cast<const char *>(both), sizeof both);
        }
        const bool a_up = courier_off_hook(a.modem), b_up = courier_off_hook(b.modem);
        if (leased) {
            if (a_up != a.up) note(a_up ? "A off hook" : "A on hook");
            if (b_up != b.up) note(b_up ? "B off hook" : "B on hook");
            a.up = a_up;
            b.up = b_up;
            for (int i = 0; i < 8; ++i) {
                a.in[i] = now < dead ? int16_t(0) : int16_t(b.out[i] * 0.7);
                b.in[i] = now < dead ? int16_t(0) : int16_t(a.out[i] * 0.7);
            }
            return;
        }
        if (joined && (!a_up || !b_up)) { joined = false; note(a_up ? "B hung up" : b_up ? "A hung up" : "both hung up"); }
        const bool a_calls = calls(a, b, a_up), b_calls = calls(b, a, b_up);
        if (!joined && a_up && b_up && (a_calls || b_calls)) { joined = true; note(a_calls ? "B answered" : "A answered"); for (End *e : {&a, &b}) { e->id.clear(); e->asked = 0; } a.exchange = b.exchange = Exchange(); }
        ring(b, a, a_calls && !b_up);
        ring(a, b, b_calls && !a_up);
        for (int i = 0; i < 8; ++i) {
            const int16_t tone_a = joined ? 0 : a.exchange.step(a_up, a.out[i]), tone_b = joined ? 0 : b.exchange.step(b_up, b.out[i]);
            a.in[i] = joined ? int16_t(b.out[i] * 0.7) : tone_a;
            b.in[i] = joined ? int16_t(a.out[i] * 0.7) : tone_b;
            for (End *e : {&a, &b})
                if (const size_t at = size_t(e->rung - 2501) * 8 + size_t(i); e->rung > 2500 && at < e->id.size()) e->in[i] = e->id[at];
        }
        if (joined && category) { answer(a, b); answer(b, a); }
    }
    void note(const std::string &what) const { std::printf("%8.3f  -- %s\n", now, what.c_str()); }

private:
    // The packet begins 80 ms after the request was heard, when that is over.
    void answer(End &to, const End &from) {
        for (int i = 0; i < 8; ++i)
            if (to.request.listen(to.out[i])) {
                note("asked who is calling");
                to.id = courier_board::russian_caller_id(from.number, category);
                to.told = 0;
                to.asked = 80;
            }
        if (to.asked && --to.asked == 0) to.asked = 1;
        for (int i = 0; to.asked == 1 && i < 8 && to.told < to.id.size(); ++i) to.in[i] = to.id[to.told++];
    }
    // Two seconds in six, with who is calling after the first.
    void ring(End &to, const End &from, bool on) {
        if (on && !to.rung && !category) to.id = courier_board::caller_id("10152038", from.number, from.name);
        to.rung = on ? to.rung + 1 : 0;
        courier_set_ring(to.modem, on && (to.rung - 1) % 6000 < 2000);
    }
    static bool calls(End &from, const End &to, bool up) {
        const std::string &dialed = from.exchange.dialed;
        const bool right = up && dialed == to.number;
        from.exchange.outcome = right ? Exchange::RING : Exchange::BUSY;
        return right;
    }
};

int main(int argc, char **argv) {
    if (argc != 4 && argc != 5) { std::fprintf(stderr, "usage: courier_session ROM[,B_ROM] DSP_ROM SCRIPT [SOUND]\n"); return 2; }
    const std::string roms = argv[1];
    const size_t comma = roms.find(',');
    Line line;
    line.a.number = "5550101";
    line.b.number = "5550102";
    const auto dsp = load(argv[2]);
    for (End *e : {&line.a, &line.b}) {
        const auto rom = load(comma == std::string::npos ? roms : e == &line.a ? roms.substr(0, comma) : roms.substr(comma + 1));
        e->modem = courier_new(rom.data(), rom.size(), dsp.data(), dsp.size(), nullptr, COURIER_BOARD_INTERNAL);
        if (!e->modem) { std::fprintf(stderr, "not a Courier's ROMs\n"); return 2; }
        courier_set_line(e->modem, 9600, 8, 'N', 1);
        courier_set_signals(e->modem, COURIER_DTR | COURIER_RTS);
    }
    std::ifstream file(argv[3]);
    if (argc == 5) line.sound.open(argv[4], std::ios::binary);
    while (line.now < 7) line.step();
    int bad = 0;
    const auto show = [&](End &e) {
        std::string s;
        for (char c : e.text.substr(e.read)) s += c == '\r' ? "" : c == '\n' ? "|" : std::string(1, c);
        std::printf("%8.3f  %c said: %s\n", line.now, &e == &line.a ? 'A' : 'B', s.c_str());
    };
    for (std::string step; !bad && std::getline(file, step);) {
        if (step.empty() || step[0] == '#') continue;
        if (step[0] == '=') { for (const double end = line.now + std::atof(step.c_str() + 1); line.now < end;) line.step(); continue; }
        if (step.compare(0, 8, "russian ") == 0) { line.category = step[8]; continue; }
        if (step == "leased" || step == "power" || step.compare(0, 4, "cut ") == 0) {
            std::printf("%8.3f  %s\n", line.now, step.c_str());
            if (step == "leased") line.leased = true;
            else if (step[0] == 'c') line.dead = line.now + std::atof(step.c_str() + 4);
            else { courier_reset(line.a.modem); courier_reset(line.b.modem); }
            continue;
        }
        if (step.size() < 2 || (step[0] != 'A' && step[0] != 'B')) { std::printf("what is \"%s\"?\n", step.c_str()); bad = 2; break; }
        End &e = step[0] == 'A' ? line.a : line.b;
        const std::string what = step.substr(2);
        std::printf("%8.3f  %s\n", line.now, step.c_str());
        if (step.compare(1, 9, "switches ") == 0) {
            courier_set_switches(e.modem, unsigned(std::strtoul(step.c_str() + 10, nullptr, 16)));
            courier_reset(e.modem);
            for (const double end = line.now + 7; line.now < end;) line.step();
        } else if (step.compare(1, 5, "name ") == 0) {
            e.name = step.substr(6);
        } else if (step.compare(1, 3, "dtr") == 0) {
            courier_set_signals(e.modem, step == std::string(1, step[0]) + "dtron" ? COURIER_DTR | COURIER_RTS : COURIER_RTS);
        } else if (step[1] == '>' || step[1] == '.') {
            const std::string typed = step[1] == '>' ? what + "\r" : what;
            courier_write(e.modem, reinterpret_cast<const uint8_t *>(typed.data()), typed.size());
        } else if (step[1] == '!') {
            if (e.text.find(what, e.read) != std::string::npos) { show(e); bad = 1; }
        } else {
            const double end = line.now + 60;
            const bool hook = step[1] == 'o';
            size_t at = std::string::npos;
            while (line.now < end) {
                if (hook ? courier_off_hook(e.modem) == (step.substr(1) == "offhook") : (at = e.text.find(what, e.read)) != std::string::npos) break;
                line.step();
            }
            if (line.now >= end) { std::printf("%8.3f  that did not come\n", line.now); show(line.a); show(line.b); bad = 1; break; }
            if (!hook) { show(e); e.read = at + what.size(); }
        }
        for (int i = 0; i < 100; ++i) line.step();
    }
    std::puts(bad ? "FAIL" : "PASS");
    courier_free(line.a.modem);
    courier_free(line.b.modem);
    return bad;
}
