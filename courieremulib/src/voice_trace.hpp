// Optional, passive taps for courier_pair. No callback into the emulated CPU.
#pragma once
#include <cstdint>
#include <vector>
#include "courieremulib.h"

namespace courier_board {
struct VoiceTrace {
    // The Vi's BD63 reads each word low byte first, then STOSW stores
    // the bytes in reverse order. BE13 writes them high byte first.
    // Both paths transfer a padding byte after a 65-byte SSB2 packet.
    struct Stream {
        std::vector<uint8_t> packets;
        int count = 0;
        uint8_t low = 0;
        bool incomplete = false;

        void observe(bool write, unsigned port, uint8_t value) {
            if (port == 0xcc) {
                incomplete |= count != 0;
                count = value == 65 ? 66 : 0;
            } else if (count && (port == 0xc0 || port == 0xc2)) {
                const bool high = write ? !(count & 1) : (count & 1);
                if ((port == 0xc2) != high) incomplete = true;
                if (write) {
                    if (count > 1) packets.push_back(value);
                } else if (port == 0xc0) low = value;
                else {
                    packets.push_back(value);
                    if (count > 1) packets.push_back(low);
                }
                --count;
            }
        }
    } tx, rx;
    std::vector<int16_t> microphone, dac;
    // FD24 advances from 1 to 2 at 854C, once per SSB2 packet.
    // Sample there, after the packet selection and status are complete.
    unsigned frame = 0, played = 0, skips = 0, repeats = 0;
    void observe_playout(unsigned next, unsigned header, unsigned status) {
        if (frame == 1 && next == 2 && (header & 1)) {
            ++played;
            if (status == 2) ++skips;
            if (status == 4) ++repeats;
        }
        frame = next;
    }
    // Passive snapshots of the Vi adaptive echo filter during digital silence.
    unsigned quiet = 0, echo_samples = 0, false_echo = 0, inverse_echo = 0;
    void observe_echo(int16_t mic, bool enabled, int16_t input, int16_t estimate, int16_t error) {
        quiet = mic ? 0 : quiet + 1;
        if (!enabled || quiet < 4000 || input) return;
        ++echo_samples;
        if (estimate) {
            ++false_echo;
            if (error == -int(estimate)) ++inverse_echo;
        }
    }
};
bool attach_voice_trace(courier_t *modem, VoiceTrace *trace);
}
