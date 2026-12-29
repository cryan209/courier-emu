// A Courier in a call with 86Box's v90modem, which is the digital end that V.90
// and x2 need, over the line that 86Box's board code has between them.
//   pcm_call ROM DSP_ROM MODE out|in BYTES [DELAY_MS [SECONDS]]
// MODE is v90, x2 or v34, for v90modem; out is a call from the Courier. DELAY_MS
// is a wait before the call, which changes the phase it starts with. With
// PCM_CALL_TRACE set it shows its progress, and with PCM_CALL_VERBOSE v90modem's log.
// Build it with courieremulib and a build of 86Box:
//   clang++ -std=c++17 -O2 -I86BOX/src/device/modem/v90modem pcm_call.cpp \\
//     libcourieremulib.a BUILD/src/device/modem/v90modem/libv90modem.a -lpthread
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

#include "../../courieremulib/include/courieremulib.h"
#include "../../courieremulib/tools/exchange.hpp"
#include "v90modem_bridge.h"

static std::vector<uint8_t> load(const char *path) {
    std::ifstream f(path, std::ios::binary);
    return {std::istreambuf_iterator<char>(f), {}};
}
static int16_t scale(int16_t v, double by) { return int16_t(std::clamp(v * by, -32767.0, 32767.0)); }
static size_t alike(const std::string &a, const std::string &b) {
    return size_t(std::mismatch(a.begin(), a.begin() + long(std::min(a.size(), b.size())), b.begin()).first - a.begin());
}

struct Far {
    std::string received, carrier, cause;
    int tx = 0, rx = 0;
    bool up = false;
};

int main(int argc, char **argv) {
    if (argc < 6) { std::fprintf(stderr, "usage: pcm_call ROM DSP_ROM MODE out|in BYTES [DELAY_MS [SECONDS]]\n"); return 2; }
    const auto rom = load(argv[1]), dsp = load(argv[2]);
    const bool incoming = !std::strcmp(argv[4], "in");
    const size_t bytes = size_t(std::atoi(argv[5]));
    const int start = 7000 + (argc > 6 ? std::atoi(argv[6]) : 0), limit = 1000 * (argc > 7 ? std::atoi(argv[7]) : 75);
    // As in char_courier_board.cpp: 3 dB, and the line's full scale to G.711's.
    const double LOSS = 0.708, TO_G711 = 1.90, FROM_G711 = 0.526;

    courier_t *m = courier_new(rom.data(), rom.size(), dsp.data(), dsp.size(), nullptr, COURIER_BOARD_INTERNAL);
    if (!m) { std::fprintf(stderr, "not a Courier's ROMs\n"); return 2; }
    // The HST of 1991 has no faster port, and its speed is that of the call but for &B1.
    const bool hst = courier_rom_model(rom.data(), rom.size()) == COURIER_MODEL_HST;
    courier_set_line(m, hst ? 38400 : 115200, 8, 'N', 1);
    courier_set_signals(m, COURIER_DTR | COURIER_RTS);

    const bool trace = std::getenv("PCM_CALL_TRACE") != nullptr; // the progress, to stderr
    Far far;
    v90m_callbacks_t calls{};
    calls.priv = &far;
    calls.on_rx_data = [](void *p, const uint8_t *d, int n) { static_cast<Far *>(p)->received.append(reinterpret_cast<const char *>(d), size_t(n)); };
    calls.on_connected = [](void *p, int, int tx, int rx, const char *carrier) {
        Far &f = *static_cast<Far *>(p);
        f.up = true; f.tx = tx; f.rx = rx; f.carrier = carrier;
    };
    calls.on_disconnected = [](void *p, const char *cause) { static_cast<Far *>(p)->cause = cause ? cause : "?"; };
    v90m_init(std::getenv("PCM_CALL_VERBOSE") != nullptr);
    v90m_claim(&calls);

    std::string down, up;
    uint32_t x = 12345;
    for (size_t i = 0; i < bytes; ++i) { x = x * 1103515245 + 12345; down += char(x >> 16); up += char(x >> 24); }

    Exchange exchange;
    exchange.outcome = Exchange::RING;
    std::deque<int16_t> heard;
    int16_t in[8]{}, out[8]{}, block[160], back[160];
    int filled = 0, ms = 0, connected = 0, joined = 0, finished = 0;
    bool talking = false, online = false, lost = false;
    size_t sent_up = 0, sent_down = 0;
    std::string text, line, received, result;
    const auto say = [&](const char *s) { courier_write(m, reinterpret_cast<const uint8_t *>(s), std::strlen(s)); };

    for (; ms < start + limit && !lost; ++ms) {
        if (ms == start - 1000) say(hst ? "AT&B1&H1\r" : "AT\r");
        if (ms == start && !incoming) say("ATDT5551234\r");
        if (ms == start && incoming) say("ATA\r");
        courier_line_write(m, in, 8);
        courier_run(m, 1000);
        courier_line_read(m, out, 8);
        const bool off_hook = courier_off_hook(m);
        if (!talking && off_hook && (incoming ? ms > start : exchange.dialed.size() >= 7)) {
            talking = true;
            joined = ms;
            heard.assign(320, 0);
            v90m_set_v8bis(false);
            v90m_start_call(V90M_LAW_ULAW, argv[3], incoming);
        }
        for (int i = 0; i < 8; ++i) {
            const int16_t tone = exchange.step(off_hook && !incoming, out[i]);
            if (!talking) { in[i] = incoming ? int16_t(0) : tone; continue; }
            block[filled++] = scale(out[i], LOSS * TO_G711);
            if (filled == 160) {
                v90m_process_block(block, back, 160, V90M_LAW_ULAW);
                heard.insert(heard.end(), back, back + 160);
                filled = 0;
            }
            in[i] = scale(heard.front(), LOSS * FROM_G711);
            heard.pop_front();
        }
        uint8_t b[256];
        for (size_t n; (n = courier_read(m, b, sizeof b));) for (size_t i = 0; i < n; ++i) {
            if (online) { received += char(b[i]); continue; }
            const char c = char(b[i] & 0x7f);
            if (c >= ' ') { line += c; continue; }
            if (line.rfind("CONNECT", 0) == 0) { result = line; online = true; connected = ms; }
            else if (talking && (line == "NO CARRIER" || line == "NO ANSWER" || line == "BUSY")) { result = line; lost = true; }
            line.clear();
        }
        if (online && !received.empty() && received[0] == '\n' && !sent_down) received.erase(0, 1);
        if (online && far.up && ms > connected + 1000) {
            if (sent_up < bytes && (courier_lamps(m) & COURIER_LAMP_CS))
                sent_up += courier_write(m, reinterpret_cast<const uint8_t *>(up.data()) + sent_up, std::min<size_t>(bytes - sent_up, hst ? 3 : 8)); // as its port has time for
            const int room = std::min(v90m_put_space(), 64);
            if (sent_down < bytes && room > 0)
                sent_down += size_t(v90m_put_data(reinterpret_cast<const uint8_t *>(down.data()) + sent_down, int(std::min<size_t>(bytes - sent_down, size_t(room)))));
            if (received.size() >= bytes && far.received.size() >= bytes) { finished = ms; break; }
        }
        if (talking && online && !off_hook) lost = true;
        if (trace && online && ms % 1000 == 0)
            std::fprintf(stderr, "%6.1f s: to Courier %zu, from it %zu, lamps %02x, codec %u Hz\n", (ms - connected) / 1000.0,
                         received.size(), far.received.size(), courier_lamps(m), [&] { courier_stats_t t; courier_stats(m, &t); return t.codec_rate; }());
    }
    const bool good = finished && received == down && far.received == up;
    std::printf("%s %-3s %-3s [%s] far: %s tx %d rx %d; trained in %.1f s; to Courier %zu of %zu, from it %zu of %zu, in %.1f s%s%s\n",
                good ? "PASS" : "FAIL", argv[3], argv[4], result.c_str(), far.carrier.c_str(), far.tx, far.rx,
                connected ? (connected - joined) / 1000.0 : 0.0, alike(received, down), bytes, alike(far.received, up), bytes,
                finished ? (finished - connected - 1000) / 1000.0 : 0.0, far.cause.empty() ? "" : "; far end: ", far.cause.c_str());
    v90m_end_call();
    v90m_destroy();
    courier_free(m);
    return !good;
}
