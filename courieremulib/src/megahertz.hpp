// The 3Com/Megahertz TC110 PC Card modem: one TMS320C5x that is controller and
// signal processor both, 512 KB of flash, a UART towards the PC and an AC01
// codec. Worked out from what the card's firmware does to its ports; the code
// addresses below are flash page:address, or a plain address in program RAM.
//
// Program 0000-7fff is RAM, and 8000-ffff the flash page that port 806f holds.
// The processor's own mask ROM (0000-0fff, once PMST's MP/MC is cleared) is not
// in the flash and has not been dumped. Without it the core fetches the RAM there.
// Commands then need only its vectors, of which the firmware puts a copy in that
// RAM (the Courier's ROM has nearly the same ones). Calls need its routines.
#pragma once

#include "c5x_core.h"

#include <algorithm>
#include <array>
#include <cstdint>
#include <deque>
#include <stdexcept>
#include <vector>

namespace courier_board {

class Megahertz {
public:
    static constexpr size_t PAGE = 0x8000, PAGES = 8;
    // The codec clock's rows (2a57) give exactly three times each V.34 symbol
    // rate from this. That the processor runs at it too is an assumption.
    static constexpr uint32_t CLOCK_HZ = 46'080'000;

    std::deque<uint8_t> from_host, to_host;

    explicit Megahertz(std::vector<uint16_t> flash) : flash_(std::move(flash)), core_(courier::C5xCore::Model::C52) {
        if (flash_.size() != PAGE * PAGES) throw std::invalid_argument("the flash is 512 KB");
        core_.configure_rom_codec(true);
        core_.set_mpmc_pin(1);
        core_.set_io_callbacks([this](uint16_t port) { return read(port); },
                               [this](uint16_t port, uint16_t v) { write(port, v); });
        reset();
    }

    void reset() {
        uart_ = {};
        clock_ = {};
        interrupt_ = false;
        core_.reset();
        core_.configure_line_frame_interrupt(5, 0xffff);
        select(0);
        // Page 0's first instructions clear 0000-7fff, so they run up here.
        core_.set_pc(0x8000);
    }

    // The PC's side of the UART.
    void set_speed(unsigned bps) { uart_.divisor = uint16_t(std::clamp(115200u / std::max(bps, 1u), 1u, 0xffffu)); }
    void set_lines(bool dtr, bool rts) {
        const uint16_t now = uint16_t((dtr ? DTR : 0) | (rts ? RTS : 0));
        const uint16_t changed = (uart_.lines ^ now) & (DTR | RTS);
        if (!changed) return;
        uart_.lines = uint16_t((uart_.lines & 0x0f) | now | changed >> 4);
        uart_.events |= EVENT_LINES;
    }

    // Run to `target` in the processor's clock.
    void advance(uint64_t target) {
        while (core_.cycle_count() < target) {
            serve_uart();
            // An interrupt is the edge of any event. The handler (1124) reads the
            // events until there are none, so the next one makes an edge again.
            if (events() && !interrupt_) {
                interrupt_ = true;
                core_.interrupt(INT2);
            }
            core_.run_cycles(std::min<uint64_t>(target - core_.cycle_count(), SLICE));
            core_.clear_line_tx();
        }
    }

    const courier::C5xCore &core() const { return core_; }
    unsigned page() const { return page_; }

private:
    static constexpr unsigned INT2 = 1; // its bit in IFR and IMR
    static constexpr unsigned SLICE = 500;
    static constexpr size_t FIFO = 16;
    // Port 805b, as the handler takes its bits apart (114e-11bb).
    enum : uint16_t { EVENT_RECEIVED = 0x01, EVENT_SENT = 0x02, EVENT_LINES = 0x08 };
    // Port 8056: RTS and DTR arrive as a 16550's CTS and DCD, their changes in
    // the low four bits (1677-1693).
    enum : uint16_t { RTS = 0x10, DTR = 0x80 };

    struct Uart {
        // The firmware starts it at 2400 bit/s (0:c27a) and reads back what the
        // PC has set since.
        uint16_t divisor = 48, enable = 0, control = 0, modem = 0, scratch = 0;
        uint16_t lines = 0, events = 0;
        bool sent = false;
        std::deque<uint8_t> received, sending;
        uint64_t next_in = 0, next_out = 0;
    } uart_;
    struct Clock { uint16_t high = 0, low = 0, part = 0, of = 0; } clock_;

    std::vector<uint16_t> flash_;
    courier::C5xCore core_;
    std::array<uint16_t, 0x20> latch_{}; // ports 8050-806f
    unsigned page_ = 0;
    bool interrupt_ = false;

    void select(unsigned page) {
        page_ = page % PAGES;
        core_.load_program(&flash_[page_ * PAGE], PAGE, 0x8000);
    }

    uint64_t character() const { return uint64_t(CLOCK_HZ) * 10 * std::max<uint16_t>(uart_.divisor, 1) / 115200; }
    // One character each way in every character's time.
    void serve_uart() {
        const uint64_t now = core_.cycle_count();
        if (!from_host.empty() && now >= uart_.next_in && uart_.received.size() < FIFO) {
            uart_.received.push_back(from_host.front());
            from_host.pop_front();
            uart_.next_in = now + character();
        }
        if (!uart_.sending.empty() && now >= uart_.next_out) {
            to_host.push_back(uart_.sending.front());
            uart_.sending.pop_front();
            uart_.next_out = now + character();
            if (uart_.sending.empty()) uart_.sent = true;
        }
    }
    uint16_t events() const {
        return uint16_t(uart_.events | (!uart_.received.empty() && (uart_.enable & 1) ? EVENT_RECEIVED : 0)
                        | (uart_.sent && (uart_.enable & 2) ? EVENT_SENT : 0));
    }

    uint16_t read(uint16_t port) {
        const uint16_t value = read_port(port);
        if (!events()) interrupt_ = false;
        return value;
    }
    uint16_t read_port(uint16_t port) {
        if (port < 0x8050 || port > 0x806f) return 0xffff;
        const bool latch = uart_.control & 0x80;
        switch (port) {
        case 0x8050: {
            if (latch) return uart_.divisor & 0xff;
            if (uart_.received.empty()) return 0;
            const uint8_t c = uart_.received.front();
            uart_.received.pop_front();
            return c;
        }
        case 0x8051: return latch ? uart_.divisor >> 8 : uart_.enable;
        case 0x8052: // reading this takes the transmitter's interrupt back (1343, 1605)
            if (!uart_.received.empty() && (uart_.enable & 1)) return 0x04;
            if (uart_.sent && (uart_.enable & 2)) { uart_.sent = false; return 0x02; }
            return 0x01;
        case 0x8053: return uart_.control;
        case 0x8054: return uart_.modem;
        case 0x8055: return uint16_t((uart_.received.empty() ? 0 : 0x01) | (uart_.sending.empty() ? 0x60 : 0));
        case 0x8056: { const uint16_t v = uart_.lines; uart_.lines &= 0xf0; return v; }
        case 0x8057: return uart_.scratch;
        case 0x8059: return 0x01; // line current, by which 0:8500 and others tell a line is there
        case 0x805b: { const uint16_t v = events(); uart_.events = 0; return v; }
        case 0x805f: return 0xc0; // no cellular cable: bit 6 (0:c241), and its EEPROM's data line idle
        default: return latch_[port - 0x8050];
        }
    }

    void write(uint16_t port, uint16_t v) {
        if (port < 0x8050 || port > 0x806f) return;
        latch_[port - 0x8050] = v;
        v &= 0xff;
        const bool latch = uart_.control & 0x80;
        switch (port) {
        case 0x8050:
            if (latch) uart_.divisor = uint16_t((uart_.divisor & 0xff00) | v);
            else {
                if (uart_.sending.empty()) uart_.next_out = std::max(uart_.next_out, core_.cycle_count() + character());
                uart_.sending.push_back(uint8_t(v));
                uart_.sent = false;
            }
            break;
        case 0x8051:
            if (latch) uart_.divisor = uint16_t((uart_.divisor & 0xff) | v << 8);
            else {
                if ((v & 2) && !(uart_.enable & 2) && uart_.sending.empty()) uart_.sent = true;
                uart_.enable = v;
            }
            break;
        case 0x8053: uart_.control = v; break;
        case 0x8054: uart_.modem = v; break;
        case 0x8057: uart_.scratch = v; break;
        // The codec's clock, as the Courier's ASIC takes it on ports 68 and 69:
        // the oscillator over (low - 1) + part / (of + 1). 8064 is written last.
        case 0x8065: clock_.low = v; break;
        case 0x8066: clock_.part = v; break;
        case 0x8067: clock_.of = v; break;
        case 0x8064: clock_.high = v; codec_clock(); break;
        case 0x806f: select(v); break;
        default: break;
        }
        if (!events()) interrupt_ = false;
    }
    void codec_clock() {
        if (clock_.low < 2) return;
        const double divisor = clock_.low - 1 + double(clock_.part) / (clock_.of + 1);
        // The core takes the codec's clock against the Courier's 40.32 MHz.
        core_.set_codec_mclk(uint32_t(40'320'000 / divisor + 0.5));
    }
};

} // namespace courier_board
