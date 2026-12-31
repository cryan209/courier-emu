// What the library's interface needs of a board, whichever it is.
#pragma once
#include <cstdint>
#include <deque>
#include <string>

#include "courieremulib.h"

namespace courier_board {
class IsdnExchange;
struct Telephone;
class SignalProcessor;
// The number for data calls in an I-modem's settings, *P2, or an empty one.
std::string imodem_number(const uint8_t *settings);
} // namespace courier_board

struct courier_modem {
    virtual ~courier_modem() = default;
    virtual void reset() = 0;
    virtual void run_for(uint32_t microseconds) = 0;
    virtual void format(uint32_t baud, int data, char parity, int stop) = 0;
    virtual void set_signals(unsigned signals) = 0;
    virtual void set_switches(unsigned) {}
    virtual void handset(bool) {}
    virtual void ring(bool) {}
    virtual void buttons(unsigned) {}
    virtual bool cable(int kind) { return kind == COURIER_CABLE_NONE; } // false if it has no socket for one
    virtual bool off_hook() const = 0;
    virtual unsigned lamps() const = 0;
    virtual unsigned status() const = 0;
    virtual const uint8_t *settings() const = 0;
    virtual const uint8_t *rom(uint64_t &changes) const = 0;
    virtual uint8_t *messages(uint64_t &) { return nullptr; }
    virtual uint8_t peek(uint32_t address) const = 0;
    virtual void stats(courier_stats_t &s) const = 0;
    // Characters to and from the computer.
    virtual std::deque<uint8_t> &sending() = 0;
    virtual std::deque<uint8_t> &received() = 0;
    // The telephone line, and the ISDN line's network, if it has them.
    virtual courier_board::SignalProcessor *voice() { return nullptr; }
    virtual courier_board::Telephone *telephone() { return nullptr; }
    // A Sportster's microphone and earpiece, if it has no voice() for them.
    virtual courier_board::Telephone *local() { return nullptr; }
    virtual courier_board::IsdnExchange *exchange() { return nullptr; }
};
