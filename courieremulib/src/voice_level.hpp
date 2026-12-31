// Playback protection for the isolated 8 kHz Vi handset.
#pragma once
#include <cmath>
#include <cstdint>

namespace courier_board {
class VoiceLevel {
    double power_[32]{}, sum_ = 0, target_ = 1, gain_ = 1;
    unsigned pos_ = 0, hold_ = 0;
public:
    // Measure the newest 4 ms before the resampler's 6 ms delay. Hold
    // through the delayed peak, then release slowly between pitch cycles.
    void observe(int16_t sample) {
        sum_ -= power_[pos_];
        power_[pos_] = double(sample) * sample;
        sum_ += power_[pos_];
        pos_ = (pos_ + 1) % 32;
        constexpr double limit = 32.0 * 3000 * 3000;
        const double wanted = sum_ > limit ? std::sqrt(limit / sum_) : 1;
        if (wanted <= target_) {
            target_ = wanted;
            hold_ = 48;
        } else if (hold_) {
            --hold_;
        } else {
            target_ = wanted;
        }
        gain_ += (target_ - gain_) / (target_ < gain_ ? 5 : 120);
    }
    double gain() const { return gain_; }
};
}
