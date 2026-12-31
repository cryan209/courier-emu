// Two Couriers as Class 1 fax modems: one calls, they exchange the frames that
// set up a page, and the caller sends one of random data.
//   courier_fax ROM[,ANSWERER_ROM] DSP_ROM SPEED BYTES
// SPEED is that of AT+FTM: 48, 72, 96, 73, 97, 121 or 145. Those of short
// training, 74 to 146, need a page at the long one first, which this does not send.
// At 24 the start of the page is usually wrong, and at 24 and 48 some lengths fail with
// "no end of data". Both look like the firmware's doing: see docs/86box-serial.md.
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
    bool pcmcia = false;
    std::string received, to_send;
    int16_t out[8]{}, in[8]{};

    void run() {
        // No faster than the port, or the modem could not stop it.
        if (!to_send.empty() && (courier_lamps(modem) & COURIER_LAMP_CS))
            to_send.erase(0, courier_write(modem, reinterpret_cast<const uint8_t *>(to_send.data()), std::min<size_t>(to_send.size(), 2)));
        courier_line_write(modem, in, 8);
        courier_run(modem, 1000);
        courier_line_read(modem, out, 8);
        uint8_t b[256];
        for (size_t n; (n = courier_read(modem, b, sizeof b));) received.append(reinterpret_cast<char *>(b), n);
    }
};

static End caller, answerer;
static Exchange exchange;
static bool up = false;
static int now = 0;

static void run(int ms = 1) {
    for (; ms > 0; --ms, ++now) {
        std::thread other([] { answerer.run(); });
        caller.run();
        other.join();
        const bool off_hook = courier_off_hook(caller.modem);
        if (off_hook && courier_off_hook(answerer.modem)) up = true;
        for (int i = 0; i < 8; ++i) {
            const int16_t tone = exchange.step(off_hook, caller.out[i]);
            caller.in[i] = up ? int16_t(answerer.out[i] / 4) : tone;
            answerer.in[i] = up ? int16_t(caller.out[i] / 4) : int16_t(0);
        }
    }
}
static void fail(const End &e, const char *what) {
    std::printf("%7.3f  %s: no %s, but \"%s\"\n", now / 1000.0, e.name, what, e.received.substr(0, 60).c_str());
    std::exit(1);
}
static void expect(End &e, const std::string &text, int ms) {
    size_t at;
    for (; (at = e.received.find(text + "\r\n")) == std::string::npos; run()) if (!ms--) fail(e, text.c_str());
    e.received.erase(0, at + text.size() + 2);
}
static void command(End &e, const char *text) {
    run(100); // what is typed during a result is lost
    e.received.clear();
    e.to_send = std::string(text) + "\r";
}
// Data ends with DLE ETX, and a DLE in it is doubled.
static void send(End &e, const std::string &data) {
    for (char c : data) e.to_send.append(c == 0x10 ? 2 : 1, c);
    e.to_send += "\x10\x03";
}
static std::string receive(End &e, int ms) {
    std::string data;
    for (size_t i = 0;; run()) {
        while (i + 1 < e.received.size()) {
            const char c = e.received[i++];
            if (c == 0x10 && e.received[i++] == 0x03) { e.received.erase(0, i); return data; }
            data += c;
        }
        if (!ms--) fail(e, "end of data");
    }
}
static void frame(End &from, End &to, const char *name, const std::string &data) {
    expect(from, "CONNECT", 30000);
    send(from, data);
    expect(to, "CONNECT", 15000);
    const std::string got = receive(to, 8000);
    if (got.compare(0, data.size(), data)) fail(to, name);
    expect(to, "OK", 1000);
    expect(from, "OK", 5000);
    std::printf("%7.3f  %s has the %s\n", now / 1000.0, to.name, name);
}
static std::string bits(const std::string &bytes) {
    std::string s;
    for (uint8_t c : bytes) for (int i = 0; i < 8; ++i) s += char('0' + (c >> i & 1));
    return s;
}

int main(int argc, char **argv) {
    if (argc < 5) { std::fprintf(stderr, "usage: courier_fax ROM[,ANSWERER_ROM] DSP_ROM SPEED BYTES\n"); return 2; }
    const std::string roms = argv[1];
    const size_t comma = roms.find(',');
    const auto dsp = load(argv[2]);
    const std::string speed = argv[3];
    caller.name = "caller  ";
    answerer.name = "answerer";
    for (End *e : {&caller, &answerer}) {
        const auto rom = load((e == &caller || comma == std::string::npos ? roms.substr(0, comma) : roms.substr(comma + 1)).c_str());
        e->modem = courier_new(rom.data(), rom.size(), dsp.data(), dsp.size(), nullptr, COURIER_BOARD_INTERNAL);
        if (!e->modem) { std::fprintf(stderr, "not a Courier's ROMs\n"); return 2; }
        e->pcmcia = courier_rom_model(rom.data(), rom.size()) == COURIER_MODEL_PCMCIA;
        // SDL0716 responds at 115200 on the emulated serial link.
        courier_set_line(e->modem, e->pcmcia ? 115200 : 19200, 8, 'N', 1);
        courier_set_signals(e->modem, COURIER_DTR | COURIER_RTS);
    }
    exchange.outcome = Exchange::RING;
    run(6000);
    for (End *e : {&caller, &answerer}) {
        if (e->pcmcia) {
            command(*e, "ATV1");
            expect(*e, "OK", 2000);
        }
        command(*e, "AT+FCLASS=1");
        expect(*e, "OK", 2000);
        // Class 1 turns on XON/XOFF, which would take the 13 out of a frame.
        command(*e, "AT&H1&R2&I0");
        expect(*e, "OK", 2000);
    }
    command(caller, "ATDT5551234");
    while (exchange.dialed.size() < 7) { if (now > 20000) fail(caller, "dialing"); run(); }
    run(2500);
    command(answerer, "ATA");
    frame(answerer, caller, "DIS", std::string("\xff\x13\x80\x00\xee\xf8", 6));
    command(answerer, "AT+FRH=3");
    command(caller, "AT+FTH=3");
    frame(caller, answerer, "DCS", std::string("\xff\x13\x83\x00\xc6\xf8", 6));
    command(answerer, ("AT+FRM=" + speed).c_str());
    command(caller, ("AT+FTM=" + speed).c_str());
    std::string page;
    uint32_t x = 1;
    for (int i = 0; i < std::atoi(argv[4]); ++i) { x = x * 1103515245 + 12345; page += char(x >> 16); }
    expect(caller, "CONNECT", 8000);
    // Six end-of-line codes end a page, 72 bits with the last bit of each set.
    // The Sportster Vi loses the last 6 to 15 of what it sends.
    static constexpr char END_OF_PAGE[] = "\x00\x08\x80\x00\x08\x80\x00\x08\x80";
    const std::string rtc(END_OF_PAGE, sizeof END_OF_PAGE - 1);
    // SDL0716 can stop before its last symbols reach the line. Send zero
    // fill after RTC so the truncated bits are not part of the page or RTC.
    send(caller, page + rtc + std::string(caller.pcmcia ? 16 : 0, '\0'));
    expect(answerer, "CONNECT", 8000);
    // The line has no bytes, so the page can start at any bit.
    const std::string sent = bits(page + (caller.pcmcia ? rtc : rtc.substr(0, 6)));
    const std::string got = bits(receive(answerer, int(page.size()) * 4 + 8000));
    const bool same = got.find(sent) != std::string::npos;
    std::printf("%7.3f  a page of %zu bytes at %s: %s\n", now / 1000.0, page.size(), speed.c_str(), same ? "correct" : "WRONG");
    for (End *e : {&caller, &answerer}) courier_free(e->modem);
    return !same;
}
