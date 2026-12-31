// Two Couriers and a telephone network: one dials, the other answers, and once
// they connect each sends the other a block of data.
//   courier_pair [--dsvd[=ANSWER_MS] [--speech|--trace-speech|--trace-echo|--trace-firmware CALLER_PCM ANSWER_PCM PREFIX]] ROM[,ANSWERER_ROM] DSP_ROM[,ANSWERER_DSP_ROM] SETTINGS|- SECONDS BYTES RECORDING|- [CALLER_INIT [ANSWERER_INIT [LOSS_DB [CABLE]]]]
// CABLE, one of COURIER_CABLE_*, puts the caller on a cellular telephone. The recording is what the caller's speaker plays.
#include <algorithm>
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
#include "../src/voice_trace.hpp"

static std::vector<uint8_t> load(const char *path) {
    std::ifstream f(path, std::ios::binary);
    return {std::istreambuf_iterator<char>(f), {}};
}

static bool write_wav(const std::string &path, const int16_t *samples, size_t count) {
    std::ofstream f(path, std::ios::binary);
    const auto number = [&](uint32_t v, int n) { while (n--) { f.put(char(v)); v >>= 8; } };
    const uint32_t bytes = uint32_t(count * 2);
    f << "RIFF"; number(36 + bytes, 4); f << "WAVEfmt "; number(16, 4); number(1, 2); number(1, 2);
    number(8000, 4); number(16000, 4); number(2, 2); number(16, 2); f << "data"; number(bytes, 4);
    for (size_t i = 0; i < count; ++i) number(uint16_t(samples[i]), 2);
    f.close();
    return bool(f);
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

// Measure one frequency over short windows so codec phase changes between
// packets don't cancel a valid tone. Compare against local leakage and silence.
struct VoiceProbe {
    VoiceProbe(int tx, int rx) : send(tx), expect(rx) {}
    int send, expect;
    std::vector<int16_t> received;
    size_t simultaneous = 0;
    bool valid = true;

    // A pair of distinct 8 kHz signed 16-bit little-endian microphone clips.
    std::vector<int16_t> speech;
    bool load_voice(const char *path) {
        const auto raw = load(path);
        if (raw.size() < 16000 || raw.size() > 60 * 16000 || raw.size() % 2) return false;
        for (size_t i = 0; i < raw.size(); i += 2)
            speech.push_back(int16_t(raw[i] | raw[i + 1] << 8));
        return true;
    }

    // Compare 20 ms RMS envelopes. Search up to 500 ms for codec and
    // transport delay, since comparing phase across TrueSpeech is unreliable.
    double match(const std::vector<int16_t> &reference) const {
        auto rms = [](const int16_t *s) {
            double power = 0;
            for (int j = 0; j < 160; ++j) power += double(s[j]) * s[j];
            return std::sqrt(power / 160);
        };
        double best = 0;
        const int frames = int(reference.size() / 160);
        for (int delay = 0; delay <= 4000; delay += 40) {
            double x = 0, y = 0, xx = 0, yy = 0, xy = 0;
            for (int j = 0; j < frames; ++j) {
                const double a = rms(reference.data() + 160 * j);
                const double b = rms(received.data() + 36000 + delay + 160 * j);
                x += a; y += b; xx += a * a; yy += b * b; xy += a * b;
            }
            const double vx = frames * xx - x * x, vy = frames * yy - y * y;
            if (vx > 0 && vy > 0) best = std::max(best, (frames * xy - x * y) / std::sqrt(vx * vy));
        }
        return best;
    }

    courier_board::VoiceTrace trace;
    bool save_trace(const std::string &base) const {
        std::printf("%s echo canceller active on %u silent samples, %u nonzero estimates, "
                    "%u exact negative residuals\n", base.c_str(), trace.echo_samples,
                    trace.false_echo, trace.inverse_echo);
        std::printf("%s SSB2 playout: %u packets, %u skips, %u repeats\n",
                    base.c_str(), trace.played, trace.skips, trace.repeats);
        const auto save = [&](const auto &stream, const char *suffix) {
            std::ofstream f(base + suffix, std::ios::binary);
            for (auto v : stream.packets) f.put(char(v));
            f.close();
            return bool(f) && !stream.incomplete && !stream.count && !stream.packets.empty()
                   && stream.packets.size() % 65 == 0;
        };
        return save(trace.tx, "-tx.bin") && save(trace.rx, "-rx.bin")
            && !trace.dac.empty()
            && write_wav(base + "-dac.wav", trace.dac.data(), trace.dac.size())
            && write_wav(base + "-mic.wav", trace.microphone.data(), trace.microphone.size());
    }

    int capture_ms = 8000;
    size_t at_start = 0, last_second = 0, previous_bytes = 0, min_bytes = SIZE_MAX;
    void step(const End &end, int ms, int overlap_end) {
        auto *m = end.modem;
        if (ms == 4500) at_start = end.received.size();
        if (ms >= 4500 && ms <= overlap_end && (ms - 4500) % 1000 == 0) {
            if (ms > 4500) min_bytes = std::min(min_bytes, end.received.size() - previous_bytes);
            previous_bytes = end.received.size();
        }
        if (ms == overlap_end - 1000) last_second = end.received.size();
        if (ms == overlap_end) simultaneous = end.received.size();
        int16_t samples[8]{};
        const size_t n = courier_voice_read(m, samples, 8);
        if (ms >= 0) received.insert(received.end(), samples, samples + n);
        if (ms < 0) return;
        valid &= n == 8;
        for (int i = 0; i < 8; ++i) {
            if (!speech.empty()) {
                const int j = (ms - 4500) * 8 + i;
                samples[i] = j >= 0 && size_t(j) < speech.size() ? speech[j] : 0;
            } else samples[i] = ms >= 4000 && ms < 7000 ?
                int16_t(8000 * std::sin(6.283185307179586 * send * (8 * ms + i) / 8000)) : 0;
        }
        valid &= courier_voice_write(m, samples, 8) == 8;
    }

    double amplitude(int hz, int first_ms, int windows) const {
        double total = 0;
        for (int w = 0; w < windows; ++w) {
            double x = 0, y = 0;
            for (int i = 0; i < 320; ++i) {
                const double phase = 6.283185307179586 * hz * i / 8000;
                const double v = received[first_ms * 8 + 320 * w + i];
                x += v * std::cos(phase);
                y += v * std::sin(phase);
            }
            total += std::hypot(x, y) / 160;
        }
        return total / windows;
    }

    bool check(const End &e, const VoiceProbe &peer, const std::string &output) const {
        if (!valid || received.size() < size_t(capture_ms) * 8 || e.connect.find("/SVD") == std::string::npos) {
            std::fprintf(stderr, "%s: missing SVD connection or incomplete voice samples\n", e.name);
            return false;
        }
        if (!speech.empty()) {
            // Measure residual handset audio while the local talker is active
            // and the far microphone has been digitally silent for 500 ms.
            size_t quiet = 0, measured = 0;
            double residual = 0;
            for (size_t i = 0; i + 160 <= std::min(speech.size(), peer.speech.size()); i += 160) {
                double power = 0, out = 0;
                for (size_t j = i; j < i + 160; ++j) {
                    quiet = peer.speech[j] ? 0 : quiet + 1;
                    power += double(speech[j]) * speech[j];
                    out += double(received[36000 + j]) * received[36000 + j];
                }
                if (quiet >= 4160 && power > 160.0 * 500 * 500) {
                    measured += 160;
                    residual += out;
                }
            }
            if (measured) std::printf("%s remote muted, local active for %zu ms, residual %.1f dBFS\n",
                e.name, measured / 8, 10 * std::log10(residual / measured / (32768.0 * 32768)));
            if (min_bytes != SIZE_MAX) std::printf("%s minimum %zu bytes per full second of transfer during speech\n",
                e.name, min_bytes);
            const double remote = match(peer.speech), local = match(speech);
            std::printf("%s speech correlation remote %.3f, local %.3f, %zu bytes during speech\n",
                        e.name, remote, local, simultaneous - at_start);
            const auto clipped = std::count_if(received.begin() + 32000, received.begin() + capture_ms * 8,
                                               [](int16_t s) { return std::abs(int(s)) >= 32767; });
            std::printf("%s %td full-scale samples, %zu bytes in last second of overlap\n",
                        e.name, clipped, simultaneous - last_second);
            if (!write_wav(output, received.data() + 32000, (capture_ms - 4000) * 8)) return false;
            if (!min_bytes || simultaneous <= last_second || clipped) return false;
            // A trace may deliberately hold one mic at zero to isolate echo.
            // Require an active local talker and residual below -60 dBFS.
            if (!trace.dac.empty() && std::all_of(peer.speech.begin(), peer.speech.end(),
                                                  [](int16_t v) { return v == 0; }))
                return measured && residual < measured * 32.768 * 32.768;
            return remote > 0.55 && remote > local + 0.10;
        }
        const double remote = amplitude(expect, 5000, 45);
        const double local = amplitude(send, 5000, 45);
        const double quiet = amplitude(expect, 7600, 10);
        std::printf("%s %d Hz remote %.0f, local %.0f, after mute %.0f, %zu bytes during tones\n",
                    e.name, expect, remote, local, quiet, simultaneous);
        return simultaneous && remote > 500 && remote > 4 * std::max(local, quiet);
    }
};

int main(int argc, char **argv) {
    const std::string mode = argc > 1 ? argv[1] : "";
    const bool dsvd = mode == "--dsvd" || mode.rfind("--dsvd=", 0) == 0;
    int answer_ms = 3000;
    if (mode.rfind("--dsvd=", 0) == 0) {
        char *end;
        const long delay = std::strtol(argv[1] + 7, &end, 10);
        if (*end || delay < 1000 || delay > 4000) {
            std::fprintf(stderr, "DSVD answer pickup must be 1000 to 4000 ms after CONNECT\n");
            return 2;
        }
        answer_ms = int(delay);
    }
    if (dsvd) { ++argv; --argc; }
    VoiceProbe caller{700, 1100}, answerer{1100, 700};
    std::string prefix;
    const bool firmware = dsvd && argc > 1 && std::string(argv[1]) == "--trace-firmware";
    const bool echo = dsvd && argc > 1 && std::string(argv[1]) == "--trace-echo";
    const bool tracing = firmware || echo || (dsvd && argc > 1 && std::string(argv[1]) == "--trace-speech");
    if (tracing || (dsvd && argc > 1 && std::string(argv[1]) == "--speech")) {
        if (argc < 11 || !*argv[4] || !caller.load_voice(argv[2]) || !answerer.load_voice(argv[3])) {
            std::fprintf(stderr, "--speech needs two 1 to 60 second 8 kHz mono s16le files and an output prefix\n");
            return 2;
        }
        prefix = argv[4];
        argv += 4;
        argc -= 4;
    }
    // Prime the serial link half a second before speech. Measure byte
    // delivery in one-second windows aligned with the microphone input.
    const int data_delay = !dsvd ? 1 : prefix.empty() ? 5 : 4;
    caller.capture_ms = answerer.capture_ms = std::max(8000, 5500 + int((std::max(caller.speech.size(), answerer.speech.size()) + 7) / 8));
    const int overlap_end = prefix.empty() ? 6800 : 4500 + int(std::min(caller.speech.size(), answerer.speech.size()) / 8);
    int connected_ms = -1;
    if (argc < 7) { std::fprintf(stderr, "usage: courier_pair [--dsvd[=ANSWER_MS] [--speech|--trace-speech|--trace-echo|--trace-firmware CALLER_PCM ANSWER_PCM PREFIX]] ROM[,ANSWERER_ROM] DSP_ROM SETTINGS|- SECONDS BYTES RECORDING|- [CALLER_INIT [ANSWERER_INIT [LOSS_DB [CABLE]]]]\n"); return 2; }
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
        if (firmware) courier_set_voice_stability(e->modem, 0);
        if (firmware || echo) courier_set_voice_echo_cancellation(e->modem, 1);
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
        if (dsvd) {
            if (connected_ms < 0 && a.online && b.online) connected_ms = ms;
            const int elapsed = connected_ms < 0 ? -1 : ms - connected_ms;
            if (tracing && elapsed == 0 &&
                (!courier_board::attach_voice_trace(a.modem, &caller.trace) ||
                 !courier_board::attach_voice_trace(b.modem, &answerer.trace))) return 2;
            if (elapsed == 1000) courier_set_handset(a.modem, 1);
            if (elapsed == answer_ms) courier_set_handset(b.modem, 1);
            caller.step(a, elapsed, overlap_end);
            answerer.step(b, elapsed, overlap_end);
        }
        if (a.online && b.online) {
            if (!connected) connected = now;
            // No faster than the port, or what waits in it goes on after CTS has fallen.
            if (now > connected + data_delay) for (End *e : {&a, &b}) if (e->sent < e->to_send.size() && (courier_lamps(e->modem) & COURIER_LAMP_CS)) {
                e->room = std::min(8.0, e->room + e->baud / 10000);
                const size_t n = courier_write(e->modem, reinterpret_cast<const uint8_t *>(e->to_send.data()) + e->sent,
                                               std::min(e->to_send.size() - e->sent, size_t(e->room)));
                e->sent += n;
                e->room -= double(n);
            }
            if (a.received.size() >= b.to_send.size() && b.received.size() >= a.to_send.size()) {
                if (!finished) finished = now;
                // A serial transfer can end in the middle of a DSP packet.
                // Let the firmware finish the mailbox transaction before
                // closing a trace, still respecting the caller's timeout.
                const bool partial = tracing && (caller.trace.tx.count || caller.trace.rx.count ||
                                                 answerer.trace.tx.count || answerer.trace.rx.count);
                if (!dsvd || (!partial && ms - connected_ms >= caller.capture_ms)) break;
            }
        }
        if (up && !a_up && !b_up) break;
    }
    if (argc > 6 && std::string(argv[6]) != "-" && !write_wav(argv[6], tape.data(), tape.size())) return 2;
    int bad = 0;
    for (const auto &pair : {std::pair<End *, End *>{&a, &b}, {&b, &a}}) {
        const bool same = pair.second->received == pair.first->to_send;
        bad += !same;
        std::printf("%s sent %zu bytes, %zu arrived%s\n", pair.first->name, pair.first->sent, pair.second->received.size(), same ? ", all correct" : ", WRONG");
    }
    if (dsvd) {
        if (tracing && (!caller.save_trace(prefix + "-caller") || !answerer.save_trace(prefix + "-answerer"))) {
            std::fprintf(stderr, "incomplete voice trace (requires 8 kHz TrueSpeech, SSN1 and SSB2)\n");
            ++bad;
        }
        bad += !caller.check(a, answerer, prefix + "-caller.wav");
        bad += !answerer.check(b, caller, prefix + "-answerer.wav");
    }
    if (finished) std::printf("the data took %.1f s\n", finished - connected - data_delay);
    std::printf("%.1f s of telephone call in %.1f s\n", ms / 1000.0 + 7, std::chrono::duration<double>(std::chrono::steady_clock::now() - began).count());
    // The cards and the external Sportster have no such lamp.
    for (const auto &end : {std::pair(&a, &roms.first), std::pair(&b, &roms.second)}) {
        const int model = courier_rom_model(end.second->data(), end.second->size());
        if (!connected || model == COURIER_MODEL_MEGAHERTZ || model == COURIER_MODEL_XJ1560 ||
            model == COURIER_MODEL_IMODEM || model == COURIER_MODEL_PCMCIA || model == COURIER_MODEL_SPORTSTER || model == COURIER_MODEL_SPORTSTER_VOICE ||
            model == COURIER_MODEL_SPORTSTER_56K || model == COURIER_MODEL_SPORTSTER_SI || model == COURIER_MODEL_SPORTSTER_MESSAGE) continue;
        const std::string &said = end.first->connect; // plain CONNECT is 300
        const bool fast = said.size() > 8 && std::atoi(said.c_str() + 8) >= 4800;
        if (fast != !!(courier_lamps(end.first->modem) & COURIER_LAMP_HS)) { ++bad; std::printf("%s HS is %s\n", end.first->name, fast ? "out" : "lit"); }
    }
    courier_free(a.modem);
    courier_free(b.modem);
    return bad || !connected;
}
