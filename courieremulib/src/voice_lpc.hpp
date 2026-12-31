// Stability of the Vi's eight-tap Q12 synthesis predictor.
#pragma once
#include <array>
#include <cmath>
#include <cstdint>

namespace courier_board {
using VoicePredictor = std::array<int16_t, 8>;

// Schur step-down for y[n] = x[n] + sum(a[k] * y[n-k]). The DSP walks
// history backwards, so the highest-order coefficient is first in B0.
inline bool stable_predictor(const VoicePredictor &words) {
    std::array<double, 8> a;
    for (int i = 0; i < 8; ++i) a[i] = words[7 - i] / 4096.0;
    for (int n = 7; n >= 0; --n) {
        const double k = a[n];
        if (!(std::abs(k) < 1)) return false;
        const auto prev = a;
        for (int j = 0; j < n; ++j)
            a[j] = (prev[j] + k * prev[n - 1 - j]) / (1 - k * k);
    }
    return true;
}
}
