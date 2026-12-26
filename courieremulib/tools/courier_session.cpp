// Two Couriers on a telephone exchange and a script of what is typed at each,
// for what needs a conversation: remote access, dial security, dialling back.
//   courier_session ROM[,B_ROM] DSP_ROM SCRIPT
// A is 5550101 and B 5550102. Each line of the script is an end, what to do and a text:
//   A>text    type it and a carriage return        A.text   type it alone
//   A<text    wait for it, in what came after the last text waited for, 60 s at most
//   A!text    it must not have come since then     =2.5     let so many seconds pass
//   Aoffhook, Aonhook    wait for that, 60 s at most
//   Aswitches 061    start again with these option switches closed, a mask in hexadecimal
//   Adtroff, Adtron  what the computer does with DTR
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
    std::string number, text;
    size_t read = 0; // of the text, by the script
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
    bool joined = false;
    double now = 0;

    // A thousandth of a second.
    void step() {
        std::thread other([&] { b.run(); });
        a.run();
        other.join();
        now += 0.001;
        const bool a_up = courier_off_hook(a.modem), b_up = courier_off_hook(b.modem);
        if (joined && (!a_up || !b_up)) { joined = false; note(a_up ? "B hung up" : b_up ? "A hung up" : "both hung up"); }
        const bool a_calls = calls(a, b, a_up), b_calls = calls(b, a, b_up);
        if (!joined && a_up && b_up && (a_calls || b_calls)) { joined = true; note(a_calls ? "B answered" : "A answered"); a.exchange = b.exchange = Exchange(); }
        const bool ring = int(now * 1000) % 6000 < 2000;
        courier_set_ring(b.modem, a_calls && !b_up && ring);
        courier_set_ring(a.modem, b_calls && !a_up && ring);
        for (int i = 0; i < 8; ++i) {
            const int16_t tone_a = joined ? 0 : a.exchange.step(a_up, a.out[i]), tone_b = joined ? 0 : b.exchange.step(b_up, b.out[i]);
            a.in[i] = joined ? int16_t(b.out[i] * 0.7) : tone_a;
            b.in[i] = joined ? int16_t(a.out[i] * 0.7) : tone_b;
        }
    }
    void note(const std::string &what) const { std::printf("%8.3f  -- %s\n", now, what.c_str()); }

private:
    static bool calls(End &from, const End &to, bool up) {
        const std::string &dialed = from.exchange.dialed;
        const bool right = up && dialed == to.number;
        from.exchange.outcome = right ? Exchange::RING : Exchange::BUSY;
        return right;
    }
};

int main(int argc, char **argv) {
    if (argc != 4) { std::fprintf(stderr, "usage: courier_session ROM[,B_ROM] DSP_ROM SCRIPT\n"); return 2; }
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
        if (step.size() < 2 || (step[0] != 'A' && step[0] != 'B')) { std::printf("what is \"%s\"?\n", step.c_str()); bad = 2; break; }
        End &e = step[0] == 'A' ? line.a : line.b;
        const std::string what = step.substr(2);
        std::printf("%8.3f  %s\n", line.now, step.c_str());
        if (step.compare(1, 9, "switches ") == 0) {
            courier_set_switches(e.modem, unsigned(std::strtoul(step.c_str() + 10, nullptr, 16)));
            courier_reset(e.modem);
            for (const double end = line.now + 7; line.now < end;) line.step();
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
