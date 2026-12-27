// The other end of a telephone line, for trying the modem on its own: dial
// tone, a DTMF receiver, then ringing, busy, or a ring of its own. As in the country
// that `sound` is set for.
#pragma once
#include <cstdint>
#include <string>

#include "../src/telephone.hpp"

class Exchange {
public:
    enum Outcome { BUSY, RING };
    Outcome outcome = BUSY;
    std::string dialed;
    bool ringing = false; // ring the modem
    const courier_board::CountryTones *sound = &courier_board::country_tones("US/Canada");

    // One sample each way at 8000 Hz.
    int16_t step(bool off_hook, int16_t from_modem) {
        ++time_;
        if (!off_hook) { state_ = ON_HOOK; dialed.clear(); return 0; }
        if (state_ == ON_HOOK) { state_ = DIAL_TONE; since_ = time_; ringing = false; }
        listen(from_modem);
        const uint64_t in = time_ - since_;
        switch (state_) {
        case DIAL_TONE: return in < 1600 ? int16_t(0) : sound->dial.sample(in - 1600);
        case DIALING:
            if (time_ - last_digit_ > 16000) { state_ = ANSWERED; since_ = time_; }
            return 0;
        case ANSWERED:
            return (outcome == BUSY ? sound->busy : sound->ring).sample(in);
        default: return 0;
        }
    }
    bool ring_voltage() const { return ringing && sound->ring.on(time_); }

private:
    enum State { ON_HOOK, DIAL_TONE, DIALING, ANSWERED } state_ = ON_HOOK;
    uint64_t time_ = 0, since_ = 0, last_digit_ = 0;
    courier_board::DtmfReceiver receiver_;

    void listen(int16_t sample) {
        const char digit = receiver_.listen(sample);
        if (digit) { dialed += digit; last_digit_ = time_; if (state_ == DIAL_TONE) state_ = DIALING; }
    }
};
