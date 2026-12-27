// The x2 upgrade of 1997. A Courier whose x2 is off calls D-Modem, which does the
// work of USRobotics' host and turns it on (its docs/x2-upgrade.md); the modem is
// saved, switched off and on, and makes an x2 call with 1000 bytes each way.
//   x2_upgrade ROM DSP_ROM FEATURES INIT HOST_INIT [DELAY_MS]
//   x2_upgrade courier714.bin tms320c5x.bin 15 '' AT+X2UP=2
//   x2_upgrade courier7314.bin tms320c5x.bin 15 ATS30=1 AT+MS=V34+X2UP=2
// FEATURES is 15, without x2, or 31. Versions after 7.1.4 need S30=1. In the environment:
// SAVE=1 does AT&F1S0=0&W after the upgrade, which puts the checksum right; OUT=FILE keeps
// the settings; ONLY=FILE makes one call with those, to HOST_INIT; MS=AT+MS=... is the
// host's setting for the x2 call; RT, UP and DN are the line's delay in samples and its
// gains; SHOW=1 and DBG=2 show the host's words and D-Modem's log.
// Build it with courieremulib and D-Modem's `dmodem` target:
//   clang++ -std=c++20 -O2 -Icourieremulib/include -IDMODEM/frontend/dmodemd \
//     x2_upgrade.cpp libcourieremulib.a $(find DMODEM_BUILD -name '*.a') -lpthread
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <fcntl.h>
#include <fstream>
#include <iterator>
#include <string>
#include <sys/socket.h>
#include <unistd.h>
#include <vector>
#include "courieremulib.h"
#include "../../courieremulib/tools/exchange.hpp"
#include "dmodem.h"
static std::vector<uint8_t> load(const char *p) { std::ifstream f(p, std::ios::binary); return {std::istreambuf_iterator<char>(f), {}}; }
static int16_t clampd(double v) { return int16_t(std::clamp(v, -32767.0, 32767.0)); }
static uint8_t enc(int16_t s) { int x = s, sg = 0; if (x < 0) { x = -x; sg = 0x80; } x = std::min(x, 32635) + 132; int e = 7; for (int m = 0x4000; e && !(x & m); m >>= 1) --e; return uint8_t(~(sg | e << 4 | ((x >> (e + 3)) & 15))); }
static int16_t dec(uint8_t u) { u = uint8_t(~u); int t = (((u & 15) << 3) + 132) << ((u >> 4) & 7); return int16_t(u & 0x80 ? 132 - t : t - 132); }
static std::string clean(std::string s) { for (char &c : s) if (c == '\r' || c == '\n') c = ' '; else c = char(c & 0x7f); std::string o; for (char c : s) if (c != ' ' || (!o.empty() && o.back() != ' ')) o += c; return o; }

static const double UPG = std::getenv("UP") ? std::atof(std::getenv("UP")) : 1, DNG = std::getenv("DN") ? std::atof(std::getenv("DN")) : 1;
struct Unit {
    courier_t *m; std::string text;
    Unit(const std::vector<uint8_t> &r, const std::vector<uint8_t> &d, const std::vector<uint8_t> &s) {
        m = courier_new(r.data(), r.size(), d.data(), d.size(), s.data(), COURIER_BOARD_EXTERNAL);
        if (!m) { std::puts("not a Courier's ROMs"); std::exit(2); }
        courier_set_line(m, 57600, 8, 'N', 1); courier_set_signals(m, COURIER_DTR | COURIER_RTS);
    }
    ~Unit() { courier_free(m); }
    void take() { uint8_t b[256]; for (size_t n; (n = courier_read(m, b, sizeof b));) text.append(reinterpret_cast<char *>(b), n); }
    void idle(int ms) { int16_t x[8]{}; while (ms--) { courier_line_write(m, x, 8); courier_run(m, 1000); courier_line_read(m, x, 8); std::memset(x, 0, 16); take(); } }
    std::string ask(const std::string &c, int ms = 1500) { text.clear(); const std::string l = c + "\r"; courier_write(m, reinterpret_cast<const uint8_t *>(l.data()), l.size()); idle(ms); return text; }
    std::vector<uint8_t> settings() { return {courier_settings(m), courier_settings(m) + 512}; }
};
static std::string features(Unit &u) {
    const std::string y = clean(u.ask("ATY14")); std::string i = clean(u.ask("ATI7", 2500)); 
    size_t a = i.find("Options"); std::string o = a == std::string::npos ? i : i.substr(a, 60);
    return "ATY14 " + y + "| " + o;
}
// One call; until `want` comes from the host, or with want empty, until 1000 bytes have gone each way.
static std::string call(Unit &u, const std::string &host_init, const std::string &want, int delay, int limit = 90000) {
    int fd[2]; socketpair(AF_UNIX, SOCK_STREAM, 0, fd); for (int f : fd) fcntl(f, F_SETFL, O_NONBLOCK);
    dmodem_config c{}; c.name = "host"; c.dte_fd = fd[0]; c.law = DMODEM_LAW_ULAW; c.init = host_init.c_str();
    dmodem *d = dmodem_create(&c);
    Exchange ex; ex.outcome = Exchange::RING;
    std::deque<int16_t> heard; int16_t in[8]{}, out[8]{}; uint8_t blk[160], back[160]; int filled = 0;
    std::string host, up, down, got; uint32_t x = 777; for (int i = 0; i < 1000; ++i) { x = x * 1103515245 + 12345; up += char('A' + (x >> 16) % 26); down += char('a' + (x >> 20) % 26); }
    u.idle(500 + delay); u.text.clear();
    const std::string dial = "ATDT5551234\r"; courier_write(u.m, reinterpret_cast<const uint8_t *>(dial.data()), dial.size());
    bool talk = false, sent = false; int ms = 0, on = 0; std::string connect, end = "time out"; size_t host_at = 0;
    for (; ms < limit; ++ms) {
        courier_line_write(u.m, in, 8); courier_run(u.m, 1000); courier_line_read(u.m, out, 8); u.take();
        const bool off = courier_off_hook(u.m);
        if (!talk && off && ex.dialed.size() >= 7) { talk = true; heard.assign(std::getenv("RT") ? std::atoi(std::getenv("RT")) : 320, 0); dmodem_answer(d); }
        for (int i = 0; i < 8; ++i) {
            const int16_t t = ex.step(off, out[i]);
            if (!talk) { in[i] = t; continue; }
            blk[filled++] = enc(clampd(out[i] * 0.708 * 1.90 * UPG));
            if (filled == 160) { dmodem_poll_dte(d); dmodem_process_g711(d, blk, back, 160); for (uint8_t b : back) heard.push_back(dec(b)); filled = 0; }
            in[i] = clampd(heard.front() * 0.708 * 0.526 * DNG); heard.pop_front();
        }
        char b[512]; for (ssize_t n; (n = read(fd[1], b, sizeof b)) > 0;) host.append(b, size_t(n));
        if (connect.empty()) { size_t a = u.text.find("CONNECT"), e; if (a != std::string::npos && (e = u.text.find('\r', a)) != std::string::npos) { connect = u.text.substr(a, e - a); on = ms; u.text.clear(); }
            else if (talk && u.text.find("NO CARRIER") != std::string::npos) { end = "NO CARRIER"; break; } continue; }
        if (!want.empty()) { size_t a = host.find(want), e; if (a != std::string::npos && (e = host.find('\r', a)) != std::string::npos) { end = host.substr(a, e - a); break; } }
        else if (!sent && ms > on + 3000) { sent = true; host_at = host.size(); courier_write(u.m, reinterpret_cast<const uint8_t *>(up.data()), up.size()); if (write(fd[1], down.data(), down.size()) < 0) {} }
        else if (sent && u.text.find(down) != std::string::npos && host.find(up, host_at) != std::string::npos) { end = "1000 bytes intact each way"; break; }
        if (!off) { end = "hung up"; break; }
    }
    if (std::getenv("SHOW")) std::printf("host said: %s\n", clean(host.substr(0, 600)).c_str());
    dmodem_hangup(d); for (int i = 0; i < 100; ++i) { std::memset(blk, 0xff, 160); dmodem_process_g711(d, blk, back, 160); }
    dmodem_destroy(d); close(fd[0]); close(fd[1]);
    courier_set_signals(u.m, COURIER_RTS); u.idle(1500); courier_set_signals(u.m, COURIER_DTR | COURIER_RTS); u.idle(1500);
    return "[" + clean(connect) + "] " + end;
}
int main(int argc, char **argv) {
    if (argc < 6) return 2;
    dmodem_set_debug(std::getenv("DBG") ? std::atoi(std::getenv("DBG")) : 0); dmodem_init();
    const auto rom = load(argv[1]), dsp = load(argv[2]); const int delay = argc > 6 ? std::atoi(argv[6]) : 0;
    std::vector<uint8_t> s(512); courier_settings_factory(s.data(), 512);
    static const uint8_t R31[3] = {0x68, 0x17, 0x02}, R15[3] = {0x28, 0x0f, 0x12};
    if (std::memcmp(&s[0xbc], R31, 3)) { std::puts("feature record is not where I think"); return 2; }
    if (std::atoi(argv[3]) == 15) { int diff = 0; for (int i = 0; i < 3; ++i) { diff += R15[i] - R31[i]; s[0xbc + i] = R15[i]; } s[511] = uint8_t(s[511] + diff); }
    std::string log = std::string("== ") + (std::strrchr(argv[1], '/') + 1) + " " + argv[4] + " " + argv[5] + "\n";
    if (const char *f = std::getenv("ONLY")) { s = load(f); Unit u(rom, dsp, s); u.idle(4000); if (*argv[4]) u.ask(argv[4]); std::printf("%s\n", call(u, std::string("ATE0\r") + argv[5] + "\r", "", delay, 45000).c_str()); return 0; }
    if (const char *f = std::getenv("MAKE")) { std::ofstream(f, std::ios::binary).write(reinterpret_cast<char *>(s.data()), 512); return 0; }
    { Unit u(rom, dsp, s); u.idle(4000);
      log += "  before:   " + features(u) + "\n"; if (*argv[4]) u.ask(argv[4]);
      if (std::getenv("PLAIN")) log += "  x2 call:  " + call(u, std::string("ATE0\r") + (std::getenv("MS") ? std::getenv("MS") : "AT+MS=X2") + "\r", "", delay) + "\n";
      log += "  upgrade:  " + call(u, std::string("ATE0\r") + argv[5] + "\r", "+X2UP:", delay) + "\n";
      log += "  no reset: " + features(u) + "\n";
      if (std::getenv("SAVE")) log += "  AT&F1S0=0&W: " + clean(u.ask("AT&F1S0=0&W", 3000)) + "\n";
      s = u.settings(); if (const char *f = std::getenv("OUT")) std::ofstream(f, std::ios::binary).write(reinterpret_cast<char *>(s.data()), 512); }
    char h[64]; std::snprintf(h, sizeof h, "%02x %02x %02x, checksum %s", s[0xbc], s[0xbd], s[0xbe], courier_settings_valid(s.data(), 512) ? "good" : "BAD"); log += std::string("  EEPROM:   ") + h + "\n";
    { Unit u(rom, dsp, s); u.idle(4000);
      log += "  power on: " + features(u) + "\n"; log += "  x2 call:  " + call(u, std::string("ATE0\r") + (std::getenv("MS") ? std::getenv("MS") : "AT+MS=X2") + "\r", "", delay) + "\n"; }
    std::fputs(log.c_str(), stdout);
}
