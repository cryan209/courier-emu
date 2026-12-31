// The Courier's board: the 80C186EB, its flash, RAM and settings EEPROM, the
// front panel, the serial cable, and the wiring to the signal processor.
#include "courieremulib.h"

#include <algorithm>
#include <cstring>
#include <deque>
#include <iterator>
#include <memory>
#include <vector>

#include "boot_block_flash.hpp"
#include "dsp.hpp"
#include "eb186.hpp"
#include "eeprom.hpp"
#include "factory_settings.hpp"
#include "flash.hpp"
#include "hst_board.hpp"
#include "i186.hpp"
#include "isdn_board.hpp"
#include "megahertz_board.hpp"
#include "modem.hpp"

using namespace courier_board;

namespace {
// By COURIER_MODEL_*. The signal processor's clock comes from an oscillator of
// its own, and is the same on both.
constexpr uint32_t CPU_CLOCKS[] = {20160000, 25804800, 25804800};
constexpr size_t BUFFER = 4096;
// How far the signal processor may fall behind while the 80186 is not looking
// at it: 25 microseconds, a fifth of a codec sample.
constexpr uint32_t DSP_SLICE = 512;
constexpr uint32_t ROM_BASE = 0x80000;
// Divides all the clocks, so that a ratio of two does not need large numbers.
constexpr uint32_t CLOCK_STEP = 161280;
static_assert(DSP_CLOCK % CLOCK_STEP == 0 && CPU_CLOCKS[0] % CLOCK_STEP == 0 && CPU_CLOCKS[1] % CLOCK_STEP == 0);

struct Board final : courier_modem {
    Board(int model, int board)
        : clock(CPU_CLOCKS[model == COURIER_MODEL_PCMCIA ? COURIER_MODEL_20MHZ : model]),
          v92(model == COURIER_MODEL_V92), pcmcia(model == COURIER_MODEL_PCMCIA),
          board_id(pcmcia ? board | 8 : board), cpu(*this), memory(0x100000), nowhere(PAGE, 0xff) {}

    // --- What the processor sees ---
    uint8_t get(uint32_t a) const { return read_page[a / PAGE][a % PAGE]; }
    uint8_t read8(uint32_t a) { return in_registers(a) ? uint8_t(register_read(a & 0xfe) >> (a & 1 ? 8 : 0)) : get(a); }
    uint16_t read16(uint32_t a) {
        if (in_registers(a)) return register_read(a & 0xfe);
        return uint16_t(get(a) | get((a + 1) & 0xfffff) << 8);
    }
    void write8(uint32_t a, uint8_t v) {
        if (in_registers(a)) register_write(a & 0xfe, v);
        else if (uint8_t *page = write_page[a / PAGE]) page[a % PAGE] = v;
        else if (!v92) write_rom(a, uint16_t(a & 1 ? v << 8 : v), a & 1 ? 0xff00 : 0xff);
        else if (in_flash(a) && flash.write(flash_address(a), v)) map();
    }
    void write16(uint32_t a, uint16_t v) {
        if (in_registers(a)) { register_write(a & 0xfe, v); return; }
        if (!v92 && a >= ROM_BASE && !(a & 1)) { write_rom(a, v, 0xffff); return; }
        if (v92 && !write_page[a / PAGE] && in_flash(a)) { if (flash.write(flash_address(a), v)) map(); return; }
        write8(a, uint8_t(v));
        write8((a + 1) & 0xfffff, uint8_t(v >> 8));
    }
    uint16_t in(uint16_t port, int size) {
        if (registers_in_io && port >= registers_base) return register_read(port & 0xfe);
        if (port >= 0x18 && (port < 0x80 || audio)) catch_up();
        const uint16_t v = port_read(port);
        return size == 1 ? v : uint16_t(v | port_read(uint16_t(port + 1)) << 8);
    }
    void out(uint16_t port, uint16_t v, int size) {
        if (registers_in_io && port >= registers_base) { register_write(port & 0xfe, v); return; }
        port_write(port, uint8_t(v));
        if (size == 2) port_write(uint16_t(port + 1), uint8_t(v >> 8));
        schedule();
    }

    // A bus cycle is four clocks and the wait states of the chip select. Where
    // several overlap the longest holds, or the shortest if one obeys READY.
    int bus_clocks(uint32_t a, bool io) const {
        if (io) return registers_in_io && a >= registers_base ? 4 : io_clocks[(a & 0xffff) >> 6];
        return memory_clocks[a >> 10];
    }
    void time_bus() {
        for (int io = 0; io < 2; ++io)
            for (uint32_t i = 0; i < 0x400; ++i) {
                int least = 15, most = 0;
                bool any = false, ready = false;
                for (unsigned reg = 0x80; reg < 0xa8; reg += 4) {
                    const uint16_t start = other[reg / 2], stop = other[reg / 2 + 1];
                    if (!(stop & 8) || !(stop & 2) != bool(io) || i < start >> 6 || (!(stop & 4) && i >= stop >> 6)) continue;
                    any = true;
                    ready |= stop & 1;
                    least = std::min(least, start & 15);
                    most = std::max(most, start & 15);
                }
                (io ? io_clocks : memory_clocks)[i] = uint8_t(4 + (!any ? 0 : ready ? least : most));
            }
    }

    // --- Where the memory is ---
    // A chip select: its start register, with the stop register after it.
    bool selected(uint32_t a, unsigned reg) const {
        const uint16_t start = other[reg / 2], stop = other[reg / 2 + 1];
        return (stop & 0x0a) == 0x0a && a >= uint32_t(start & 0xffc0) << 4 && ((stop & 4) || a < uint32_t(stop & 0xffc0) << 4);
    }
    bool in_flash(uint32_t a) const { return !selected(a, 0xa0) && selected(a, 0xa4); }
    // GCS2 is the flash's highest address line, and low when selected.
    uint32_t flash_address(uint32_t a) const { return (a & 0x7ffff) | (selected(a, 0x88) ? 0 : 0x80000); }
    // P1.6 is the programming voltage: on when low.
    void write_rom(uint32_t a, uint16_t v, uint16_t mask) {
        const bool array = boot_flash.array();
        boot_flash.write(a, v, mask, !(other[0x56 / 2] & 0x40));
        for (uint32_t i = 0; !boot_flash.array() && i < PAGE; ++i) nowhere[i] = boot_flash.read(i);
        if (boot_flash.array() != array) map();
    }
    void map() {
        for (uint32_t a = 0; a < 0x100000; a += PAGE) {
            const uint8_t *read = memory.data() + a;
            uint8_t *write = a < ROM_BASE ? memory.data() + a : nullptr;
            if (!v92 && !write && !boot_flash.array()) read = nowhere.data();
            if (v92) {
                read = nowhere.data();
                write = nullptr;
                if (selected(a, 0xa0)) read = write = memory.data() + (a & 0x3ffff);
                else if (in_flash(a)) read = flash.identify() ? identity.data() : flash.data.data() + flash_address(a);
            }
            read_page[a / PAGE] = read;
            write_page[a / PAGE] = write;
        }
    }

    // --- The processor's own registers ---
    bool in_registers(uint32_t a) const { return !registers_in_io && (a & 0xfff00) == registers_base; }
    uint16_t register_read(unsigned reg) {
        settle();
        if (reg >= 0x02 && reg <= 0x1e) return interrupts.read(reg);
        if (reg >= 0x30 && reg <= 0x46) return timers.read(reg);
        if (reg >= 0x60 && reg <= 0x6a) return serial.read(reg);
        if (reg == 0x52) return pins(0x50, 0xff);
        // Port 2: bit 5 is the receive line, bit 7 the EEPROM's data. Bits 0, 2,
        // 4 and 5 are inputs whatever the direction register says. Bit 6 is
        // option switch 1, the DTR override: high when it is off.
        if (reg == 0x5a) {
            // The Vi's autobaud ISR at 8175 samples bit 4 (RCL AL,4).
            const unsigned rx = sportster ? 0x10 : 0x20;
            const unsigned inputs = switches & COURIER_SWITCH_DTR_OVERRIDE ? 0x3f : 0x7f;
            return pins(0x58, uint8_t((inputs & (line.level() ? 0xff : ~rx)) | (sportster || eeprom.out() ? 0x80 : 0)), 0x35);
        }
        return other[reg / 2];
    }
    // A pin gives its latch if it is an output and its input if it is not.
    uint8_t pins(unsigned port, uint8_t input, uint8_t only_inputs = 0) const {
        const uint16_t inputs = other[port / 2] | only_inputs, latched = other[(port + 6) / 2];
        return uint8_t((input & inputs) | (latched & ~inputs));
    }
    void register_write(unsigned reg, uint16_t v) {
        settle();
        if (reg >= 0x02 && reg <= 0x1e) interrupts.write(reg, v);
        else if (reg >= 0x30 && reg <= 0x46) timers.write(reg, v);
        else if (reg >= 0x60 && reg <= 0x6a) {
            const int byte = serial.write(reg, v, cycles());
            if (byte >= 0 && from_modem.size() < BUFFER) from_modem.push_back(uint8_t(byte));
        } else {
            other[reg / 2] = v;
            if (reg >= 0x80 && reg <= 0xa6) time_bus();
            if (v92 && reg >= 0x80 && reg <= 0xa6) map();
            if (reg == 0xa8) {
                registers_in_io = !(v & 0x1000);
                registers_base = registers_in_io ? (v & 0xffu) << 8 : (v & 0xfffu) << 8;
                cpu.escape_trap = v & 0x8000;
            }
            if (reg == 0x56 && dsp) {
                catch_up();
                // Vi loader B7DB releases reset then pulses P1.2 for NMI.
                // BE4F pulses P1.4 after writing the voice mailbox.
                if (audio) audio->pins(!(v & 0x80), !(audio_control & 8), !(v & 0x10));
                dsp->pins(!(v & 2), !(v & (sportster ? 4 : 8)), !sportster && !(v & 0x80));
            }
            if (!sportster && (reg == 0x56 || reg == 0x5e))
                eeprom.pins(other[0x56 / 2] & 0x20, other[0x56 / 2] & 0x04, other[0x5e / 2] & 0x80);
        }
        schedule();
    }

    // --- The board's ports ---
    void port_write(uint16_t port, uint8_t v) {
        if (dsp && Mailbox::cpu_port(port)) { catch_up(); dsp->mailbox.cpu_write(port, v); return; }
        // The Vi's settings chip, by its routines at 6BAD to 6CB9.
        if (sportster && port == 0x92) eeprom.pins(v & 1, v & 2, v & 4);
        // The Vi audio loader at B81E uses the second mailbox at +80h
        // and pulses bit 3 of port 92h after releasing P1.7.
        if (audio && port == 0x92) {
            catch_up();
            audio_control = v;
            audio->pins(!(other[0x56 / 2] & 0x80), !(v & 8), !(other[0x56 / 2] & 0x10));
            return;
        }
        if (audio && port >= 0x80 && Mailbox::cpu_port(port - 0x80)) {
            catch_up();
            auto &box = audio->mailbox;
            // BC5B ends a status read with 80h even when the poll timed out.
            // Only arm recovery if that empty read is followed by the Vi's
            // 0101h start command (DSP port 5E, host D8/DA).
            if (port == 0x9c) {
                voice_poll_expired = v == 0x80 && box.cpu_read(0x1c) == 0;
                voice_start = NEVER;
            }
            if (port == 0x9e && v == 1) {
                if (voice_poll_expired && box.dsp_read(0x5e) == 0x0101)
                    voice_start = cycles();
                voice_poll_expired = false;
            }
            if (audio->trace) audio->trace->rx.observe(true, port, v);
            box.cpu_write(port - 0x80, v);
            return;
        }
        if (port >= sizeof latch) return;
        // The firmware pulses this bit at least every 0.4 s. The board
        // resets itself about 1.5 s after the pulses stop.
        if (port == 0 && (v & ~latch[0] & 0x40)) { watchdog = cycles() + clock * 3ull / 2; schedule(); }
        latch[port] = v;
        if (port == 0x10) relays_set = true;
        if (!dsp) return;
        catch_up();
        dsp->off_hook = off_hook();
        // The gate is open when low. The level is ATL's two bits; what each
        // step is worth has not been measured.
        static constexpr double GAIN[] = {0.25, 0.4, 0.63, 1.0};
        dsp->speaker_gain = latch[0x12] & 0x10 ? 0 : GAIN[latch[0x12] >> 5 & 3];
    }
    // Bit 0 is the hook relay. In most countries bit 2 goes low 10 ms after it, but not
    // as the UK, where all of them stay high. They are too before the first write.
    // On the PCMCIA card the same firmware output goes low to seize the line.
    bool off_hook() const override { return relays_set && (bool(latch[0x10] & 0x01) != pcmcia); }
    // The board returns what the computer sends by itself while this is low. The
    // firmware has it so after ATE1, until a call.
    bool echo() const { return !(latch[0x0c] & 0x20); }
    uint8_t port_read(uint16_t port) const {
        if (audio && port >= 0x80 && Mailbox::cpu_port(port - 0x80)) {
            const auto value = audio->mailbox.cpu_read(port - 0x80);
            if (audio->trace) audio->trace->tx.observe(false, port, value);
            return value;
        }
        if (dsp && Mailbox::cpu_port(port)) return dsp->mailbox.cpu_read(port);
        // AT-SPH? (649E -> 1BEB) reads the active-low hook switch.
        if (sportster && port == 0x92) return eeprom.out() ? 0xff : 0xfe;
        if (sportster && port == 0x94) return handset_up ? 0x7f : 0xff;
        switch (port) {
        // Four inputs nothing drives, the latch's own outputs, and the second
        // serial port's receive flag, which has nothing to receive.
        case 0x00: return uint8_t(0x33 | (latch[0] & 0xc4));
        case 0x10: case 0x12: return uint8_t(~switch_pins(port));
        case 0x14: {
            uint8_t v = uint8_t(~switch_pins(port));
            // The ring detector follows the ringing current, 20 cycles a
            // second, and pulls low on one half of each. The Si3034 can
            // rectify it instead, and then pulls low on the peak of each half.
            if (ringing && (v92 && dsp && dsp->rectifies_ring() ? cycles() / (clock / 160) % 2 : cycles() / (clock / 40) % 2)) v &= uint8_t(~0x02);
            if (signals & COURIER_DTR) v &= uint8_t(~0x01); // DTR is low when asserted
            if (!strap()) v &= uint8_t(~0x08);
            return v;
        }
        default: return 0xff;
        }
    }
    // Which option switches pull a pin of this port low when closed, found by
    // what the firmware does, and says in ATY15, with each pin low.
    uint8_t switch_pins(uint16_t port) const {
        static constexpr struct { uint16_t of; uint8_t port, mask; } V92_PINS[] = {
            {COURIER_SWITCH_RESULT_CODES, 0x14, 0x20}, {COURIER_SWITCH_NUMERIC, 0x10, 0x02}, {COURIER_SWITCH_NO_AUTO_ANSWER, 0x14, 0x10},
            {COURIER_SWITCH_NO_ECHO, 0x12, 0x10}, {COURIER_SWITCH_FACTORY, 0x12, 0x08}, {COURIER_SWITCH_CARRIER_OVERRIDE, 0x14, 0x04},
            {COURIER_SWITCH_ESCAPE, 0x12, 0x20}, {COURIER_SWITCH_COMMANDS, 0x12, 0x40}};
        if (!v92) {
            if (port == 0x14) return switches & COURIER_SWITCH_CARRIER_OVERRIDE ? 0x04 : 0;
            if (port != 0x12) return 0;
            // In the flags' order, but the external modem has these two the other way round.
            const uint8_t low = uint8_t(switches), two = low & (COURIER_SWITCH_QUIET_ANSWER | COURIER_SWITCH_FACTORY);
            if (board_id == COURIER_BOARD_INTERNAL || !two || two == (COURIER_SWITCH_QUIET_ANSWER | COURIER_SWITCH_FACTORY)) return low;
            return uint8_t(low ^ (COURIER_SWITCH_QUIET_ANSWER | COURIER_SWITCH_FACTORY));
        }
        uint8_t low = 0;
        for (const auto &p : V92_PINS) if (port == p.port && switches & p.of) low |= p.mask;
        return low;
    }
    // The firmware pulls four lines low in turn to read the board's number.
    bool strap() const {
        static constexpr struct { uint8_t port, mask, bit; } LINES[] = {
            {0x14, 0x40, 3}, {0x12, 0x02, 2}, {0x14, 0x10, 1}, {0x14, 0x20, 0}};
        for (const auto &l : LINES)
            if (!(latch[l.port] & l.mask)) return board_id >> l.bit & 1;
        return true;
    }

    // --- Time ---
    uint64_t cycles() const { return now >> 16; }
    void request(unsigned events) {
        for (int i = 0; i < 3; ++i) if (events >> i & 1) interrupts.timer(i);
        // Timer 0 runs at exactly 5 ms with its interrupt off, which leaves
        // only its output pin to provide the 5 ms tick.
        // Inferred from the firmware, not traced on a board.
        if (events & Timers::T0OUT) {
            // Vi vector 0C (05AF) counts the 5 ms timeouts.
            const auto tick = sportster ? Interrupts::INT0 : Interrupts::INT3;
            interrupts.pin(tick, false);
            interrupts.pin(tick, true);
        }
    }
    void line_changed() {
        const bool high = line.level();
        // The line goes to INT1 as it is and to timer 1's input inverted, so
        // the timer runs for the length of a start bit and INT1 ends it.
        request(timers.advance(cycles()));
        timers.gate(!high);
        interrupts.pin(Interrupts::INT1, high);
        serial.line(high, cycles());
    }
    // The DSP's XF pin drops for a moment every third codec sample.
    // Its return is the edge the 80186 takes.
    void catch_up() {
        if (!dsp) return;
        const auto target = cycles() * (DSP_CLOCK / CLOCK_STEP) / (clock / CLOCK_STEP);
        if (audio) {
            // INT3 is the voice packet handler's, BE5F. It follows XF itself: the
            // DSP's ROM leaves XF low after a download, and only its return high
            // at the end of the first packet's pulse is a request.
            const bool was = audio->xf(), fell = audio->advance(target) != 0, high = audio->xf();
            // Compatibility for simultaneous pickup. The tone can finish
            // after the supervisor has moved on. The DSP then waits at
            // 87CA for the old zero status to be consumed before it can
            // process the queued start. Allow a full 5 ms voice frame for
            // normal handling. Retire only that late word, never packet data.
            if (voice_start != NEVER && cycles() - voice_start >= clock / 200) {
                auto &box = audio->mailbox;
                if (cycles() - voice_start >= clock / 100 || !handset_up) {
                    voice_start = NEVER;
                } else if (box.cpu_read(0x1c) == 1 && box.cpu_read(0x58) == 0 && box.cpu_read(0x5a) == 0) {
                    box.cpu_write(0x1c, 1);
                    voice_start = NEVER;
                }
            }
            if (fell || !was) interrupts.pin(Interrupts::INT3, false);
            interrupts.pin(Interrupts::INT3, high);
        }
        if (dsp->advance(target)) {
            // Vi vector 0E (058C) counts DSP frames for the DTMF delays.
            const auto xf = sportster ? Interrupts::INT2 : Interrupts::INT0;
            interrupts.pin(xf, false);
            interrupts.pin(xf, true);
        }
    }
    // Bring every device up to the present.
    void settle() {
        if (!line.busy() && !to_modem.empty()) {
            line.send(to_modem.front(), cycles());
            to_modem.pop_front();
            line_changed();
        }
        while (line.next() <= cycles()) {
            line.advance();
            if (!line.busy() && echo() && from_modem.size() < BUFFER) from_modem.push_back(line.character());
            if (!line.busy() && !to_modem.empty()) {
                line.send(to_modem.front(), cycles());
                to_modem.pop_front();
            }
            line_changed();
        }
        request(timers.advance(cycles()));
        const unsigned events = serial.advance(cycles());
        if (events & Serial::RECEIVED) interrupts.serial(false);
        if (events & Serial::SENT) interrupts.serial(true);
        catch_up();
    }
    void schedule() { next_event = std::min({line.next(), timers.next(), serial.next(), dsp ? cycles() + DSP_SLICE : NEVER, watchdog}); }

    void run(uint64_t length) {
        // The last instruction usually runs a little past the end. The next
        // run is shorter by that much, or the line would gain a sample.
        const uint64_t end = due += length;
        settle();
        schedule();
        while (now < end) {
            if (cycles() >= watchdog) {
                // What it has already sent is on its way to the computer.
                auto sent = std::move(from_modem);
                reset();
                from_modem = std::move(sent);
            }
            if (cycles() >= next_event) { settle(); schedule(); }
            if (interrupts.pending() && (cpu.f & cpu.IF) && !cpu.shadow) {
                const unsigned vector = interrupts.acknowledge();
                ++taken[vector];
                cpu.acknowledge(vector);
                now += uint64_t(cpu.take_clocks()) << 16;
            }
            if (cpu.halted) {
                now = std::max(now, std::min(end, next_event == NEVER ? end : next_event << 16));
                if (cycles() < next_event) break;
                continue;
            }
            cpu.step();
            ++instructions;
            now += uint64_t(cpu.take_clocks()) << 16;
        }
    }

    void reset() override {
        std::fill(memory.begin(), memory.begin() + ROM_BASE, uint8_t(0));
        std::memset(latch, 0xff, sizeof latch);
        latch[0] = 0;
        relays_set = false;
        watchdog = NEVER;
        std::memset(other, 0, sizeof other);
        other[0xa4 / 2] = 0xffcf;
        other[0xa6 / 2] = 0xffce;
        time_bus();
        flash.reset();
        boot_flash.reset();
        map();
        registers_in_io = true;
        registers_base = 0xff00;
        to_modem.clear();
        from_modem.clear();
        interrupts.reset();
        timers.reset(cycles());
        serial.reset();
        serial.external_bit = external_bit;
        serial.cts(signals & COURIER_RTS, cycles());
        if (dsp) { dsp->pins(true, false, false); dsp->mailbox.reset(); dsp->off_hook = false; dsp->speaker_gain = 0; }
        audio_control = 0xff;
        voice_poll_expired = false;
        voice_start = NEVER;
        if (audio) { audio->pins(true, false, false); audio->mailbox.reset(); }
        cpu.reset();
        cpu.escape_trap = false;
        line_changed();
        schedule();
    }

    // --- What the interface asks ---
    void run_for(uint32_t us) override {
        part += uint64_t(us) * clock;
        const uint64_t whole = part / 1000000;
        part %= 1000000;
        run(whole << 16);
    }
    uint64_t external_bit = 0;
    void format(uint32_t baud, int data, char parity, int stop) override {
        line.format(double(clock) / baud, data, parity, stop);
        // The internal Vi leaves S0BAUD at 2. Approximate its external
        // serial clock with the bit period selected by the host UART.
        if (sportster) serial.external_bit = external_bit = (clock + baud / 2) / baud;
    }
    void set_signals(unsigned now_on) override {
        signals = now_on;
        serial.cts(signals & COURIER_RTS, cycles());
    }
    void set_switches(unsigned closed) override { switches = closed; }
    void ring(bool on) override { ringing = on; if (dsp) dsp->ringing = on; }
    std::deque<uint8_t> &sending() override { return to_modem; }
    std::deque<uint8_t> &received() override { return from_modem; }
    // Its switch is on the voice DSP's BIO as well, taken from the program: 8118
    // plays what arrives only with BIO low or the speakerphone on.
    void handset(bool up) override {
        handset_up = up;
        if (audio) { catch_up(); audio->bio(up); }
    }
    SignalProcessor *voice() override { return audio.get(); }
    Telephone *telephone() override { return dsp.get(); }
    unsigned lamps() const override {
        const uint8_t panel = latch[0x14];
        return (panel & 0x10 ? 0 : COURIER_LAMP_AA) | (panel & 0x01 ? 0 : COURIER_LAMP_CD) |
               (off_hook() ? COURIER_LAMP_OH : 0) |
               (latch[0x12] & 0x02 ? 0 : COURIER_LAMP_MR) | (panel & 0x02 ? 0 : COURIER_LAMP_CS) |
               (panel & 0x80 ? 0 : COURIER_LAMP_SYN) | (panel & 0x20 ? 0 : COURIER_LAMP_ARQ) |
               (panel & 0x40 ? 0 : COURIER_LAMP_HS);
    }
    unsigned status() const override {
        const uint8_t panel = latch[0x14];
        return (panel & 0x02 ? 0 : COURIER_CTS) | (panel & 0x08 ? 0 : COURIER_DSR) | (panel & 0x01 ? 0 : COURIER_DCD);
    }
    const uint8_t *settings() const override { return v92 ? flash.data.data() + Flash::SETTINGS : eeprom.data.data(); }
    const uint8_t *rom(uint64_t &changes) const override {
        changes = v92 ? flash.changes : boot_flash.changes;
        return v92 ? flash.data.data() : memory.data() + ROM_BASE;
    }
    uint8_t peek(uint32_t a) const override { return memory[a]; }
    void stats(courier_stats_t &s) const override {
        s.cycles = cycles();
        s.instructions = instructions;
        std::copy(std::begin(taken), std::end(taken), s.interrupts);
        s.faults = cpu.faults;
        s.cs = cpu.s[cpu.CS];
        s.ip = cpu.ip;
        if (!dsp) return;
        s.dsp_pc = dsp->core().program_counter();
        s.codec_rate = dsp->sample_rate();
        s.dsp_instructions = dsp->core().instruction_count();
        s.dsp_faults = dsp->faults();
    }

    const uint32_t clock;
    uint64_t part = 0; // of a cycle that run() still owes, in millionths
    const bool v92, pcmcia;
    bool sportster = false, handset_up = false;
    int board_id;
    unsigned signals = 0, switches = COURIER_SWITCHES_DEFAULT;
    bool ringing = false;
    std::unique_ptr<SignalProcessor> dsp, audio;
    uint8_t audio_control = 0xff;
    bool voice_poll_expired = false;
    uint64_t voice_start = NEVER;
    I186<Board, true> cpu;
    uint8_t memory_clocks[0x400]{}, io_clocks[0x400]{};
    static constexpr uint32_t PAGE = 0x400;
    std::vector<uint8_t> memory, nowhere, identity;
    const uint8_t *read_page[0x100000 / PAGE]{};
    uint8_t *write_page[0x100000 / PAGE]{};
    Flash flash;
    BootBlockFlash boot_flash{memory.data() + ROM_BASE};
    Interrupts interrupts;
    Timers timers;
    Serial serial;
    SerialLine line;
    Eeprom eeprom;
    uint8_t latch[0x60]{};
    bool relays_set = false;
    uint16_t other[128]{};
    bool registers_in_io = true;
    uint32_t registers_base = 0xff00;
    uint64_t now = 0, due = 0, next_event = 0, watchdog = NEVER, instructions = 0, taken[32]{};
    std::deque<uint8_t> to_modem, from_modem;
};
} // namespace

template <typename T> static size_t take(std::deque<T> &from, T *to, size_t count) {
    count = std::min(count, from.size());
    std::copy_n(from.begin(), count, to);
    from.erase(from.begin(), from.begin() + long(count));
    return count;
}

bool courier_board::attach_voice_trace(courier_t *modem, VoiceTrace *trace) {
    auto *voice = modem->voice();
    if (!voice) return false;
    voice->trace = trace;
    return true;
}

extern "C" {

// Its table has a name in 16 bytes, filled up with ! and spaces, and what goes with it. In
// versions before 7.4.16 an entry is 110 bytes. The I-modem's has a ! before most names,
// but not all, and an entry is from there. NULL if there is no such country.
static const uint8_t *country_entry(const uint8_t *rom, size_t size, int country) {
    static const char first[] = "US/Canada!";
    const int model = courier_rom_model(rom, size);
    const size_t entry = model == COURIER_MODEL_V92 ? 128 : model == COURIER_MODEL_IMODEM ? 114 : 121;
    if (model < 0 || model == COURIER_MODEL_MEGAHERTZ || model == COURIER_MODEL_XJ1560 ||
        model == COURIER_MODEL_HST || model == COURIER_MODEL_PCMCIA || model == COURIER_MODEL_SPORTSTER || model == COURIER_MODEL_SPORTSTER_VOICE ||
        model == COURIER_MODEL_SPORTSTER_56K || model == COURIER_MODEL_SPORTSTER_SI || model == COURIER_MODEL_SPORTSTER_MESSAGE || country < 0 || country > 0xff) return nullptr;
    const uint8_t *at = std::search(rom, rom + size, first, first + sizeof first - 1);
    if (size_t(rom + size - at) < entry * size_t(country + 1)) return nullptr;
    if (country && at[entry] != 'J' && at[entry] != 'U') return nullptr; // Japan or UK is the second
    at += entry * size_t(country);
    if (model == COURIER_MODEL_IMODEM && at[-1] != '!') --at;
    int length = 0;
    while (length < COURIER_COUNTRY_LENGTH && at[length] >= ' ' && at[length] < 0x7f && at[length] != '!') ++length;
    return length >= 2 && length < COURIER_COUNTRY_LENGTH && at[length] == '!' ? at : nullptr;
}
int courier_rom_country(const uint8_t *rom, size_t size, int country, char *name) {
    const uint8_t *at = country_entry(rom, size, country);
    if (!at) return -1;
    while (*at != '!') *name++ = char(*at++);
    *name = 0;
    return 0;
}
int courier_settings_set_country(uint8_t *settings, size_t size, const uint8_t *rom, size_t rom_size, int country) {
    static const struct { const char *name; int at; } TIMES[] = {{"S6", 23}, {"S7", 26}, {"S8", 30}, {"S11", 37}};
    const uint8_t *entry = country_entry(rom, rom_size, country);
    if (!entry || courier_settings_set(settings, size, "COUNTRY", country) < 0) return -1;
    if (size == COURIER_IMODEM_SETTINGS_SIZE) return 0; // it does not dial with tones
    for (const auto &x : TIMES) courier_settings_set(settings, size, x.name, entry[x.at]);
    // The byte before S39 has the signal made louder by up to 15 dB, which S39 takes
    // back. Where it is 0 the level is the usual one.
    std::vector<uint8_t> factory(size);
    courier_settings_factory(factory.data(), size);
    courier_settings_set(settings, size, "S39", entry[49] ? entry[49] : courier_settings_get(factory.data(), size, "S39"));
    return 0;
}

int courier_rom_model(const uint8_t *rom, size_t size) {
    static const char name[] = "USRobotics";
    if (rom && HstBoard::recognises(rom, size)) return COURIER_MODEL_HST;
    if (rom && IsdnBoard::recognises(rom, size)) return COURIER_MODEL_IMODEM;
    if (const auto *card = rom ? MegahertzBoard::recognise(rom, size) : nullptr)
        return card == &Megahertz::SPORTSTER ? COURIER_MODEL_SPORTSTER : card == &Megahertz::SPORTSTER_SI ? COURIER_MODEL_SPORTSTER_SI : card == &Megahertz::SPORTSTER_56K ? COURIER_MODEL_SPORTSTER_56K : card == &Megahertz::SPORTSTER_MESSAGE ? COURIER_MODEL_SPORTSTER_MESSAGE :
            card == &Megahertz::SPORTSTER_VOICE ? COURIER_MODEL_SPORTSTER_VOICE : card == &Megahertz::XJ1560 ? COURIER_MODEL_XJ1560 : COURIER_MODEL_MEGAHERTZ;
    if (rom && size == COURIER_V92_ROM_SIZE && !std::memcmp(rom + size - 16, "\xfa\xba\xa4\xff", 4)) return COURIER_MODEL_V92;
    // Every one opens the reset vector with CLI and MOV DX,0FFA4h.
    if (!rom || size != COURIER_ROM_SIZE || std::memcmp(rom + size - 16, "\xfa\xba\xa4\xff", 4) ||
        std::search(rom, rom + size, name, name + sizeof name - 1) == rom + size)
        return -1;
    static constexpr char pcmcia[] = "USRobotics Courier V.Everything PCMCIA";
    if (!std::memcmp(rom + size - 8, "\xea\xc3\x19\x00\xfc", 5) &&
        std::search(rom, rom + size, pcmcia, pcmcia + sizeof pcmcia - 1) != rom + size)
        return COURIER_MODEL_PCMCIA;
    // The firmware sets timer 0 to 5 ms of its own board's clock, a quarter of
    // which the timer counts: MOV word ptr [0FF32h],count.
    static const uint8_t set[] = {0xc7, 0x06, 0x32, 0xff};
    const uint8_t *at = std::search(rom, rom + size - 16, set, set + sizeof set);
    const uint32_t count = at[4] | at[5] << 8;
    for (size_t i = 0; i < COURIER_MODEL_V92; ++i)
        if (count == CPU_CLOCKS[i] / 4 / 200) return int(i);
    return -1;
}
int courier_rom_whole(const uint8_t *rom, size_t size) {
    if (courier_rom_model(rom, size) != COURIER_MODEL_IMODEM) return 0;
    unsigned crc = 0xffff; // as in HDLC, and "Calculating CRC..." is of this
    for (size_t i = 0; i < size - 2; ++i) {
        crc ^= rom[i];
        for (int bit = 0; bit < 8; ++bit) crc = crc >> 1 ^ (crc & 1 ? 0x8408 : 0);
    }
    return unsigned(rom[size - 2] | rom[size - 1] << 8) == (crc ^ 0xffff);
}
// The Vi has a record of what it was sold with, like the Courier's in
// settings.cpp but one byte further on. Without bit 0, Class 1 fax, which ATI3
// and ATI7 say it has, AT+FCLASS=1 is an error. A chip without the record is not
// a Vi's: it gets an empty one, but for Y0, to start from what AT&W saves.
static void vi_settings(uint8_t *settings) {
    uint8_t *r = settings + 0xc9;
    const uint8_t a = uint8_t((r[0] >> 2 | r[0] << 6) + 5), b = uint8_t((r[1] << 1 | r[1] >> 7) - 15), c = r[2] ^ 0x1d;
    if (a == b || a == c || b == c) return;
    static constexpr uint8_t CLASS_1[] = {0xf3, 0x08, 0x1c};
    std::memset(settings, 0xff, COURIER_SETTINGS_SIZE);
    std::memcpy(r, CLASS_1, sizeof CLASS_1);
    settings[0xde] = settings[0xdf] = 0;
}
courier_t *courier_new(const uint8_t *rom, size_t size, const uint8_t *dsp_rom, size_t dsp_size,
                       const uint8_t *settings, int board_id) {
    const int model = courier_rom_model(rom, size);
    if (model < 0) return nullptr;
    if (model == COURIER_MODEL_HST)
        return dsp_rom && !HstBoard::dsp_recognises(dsp_rom, dsp_size) ? nullptr : new HstBoard(rom, dsp_rom, settings);
    // The DSP's starts with a branch, 7980, low byte first: this catches a dump
    // with its bytes swapped, which is otherwise a modem without a dial tone.
    if (model == COURIER_MODEL_IMODEM) {
        if (!dsp_rom || dsp_size != COURIER_DSP_ROM_SIZE || dsp_rom[0] != 0x80 || dsp_rom[1] != 0x79) return nullptr;
        return new IsdnBoard(rom, dsp_rom, settings);
    }
    // The 403's ROM, of the same size, has another library.
    const bool rom_3453b = dsp_rom && dsp_size == COURIER_DSP_ROM_SIZE && !std::memcmp(dsp_rom, "\x80\x79\xd5\x0d", 4);
    if (const auto *card = MegahertzBoard::recognise(rom, size)) {
        // The Sportster 33600's starts as the 3453B's does, and has more after it.
        const bool its_own = card->processor == courier::C5xCore::Model::SPORTSTER ? dsp_rom && dsp_size == COURIER_SPORTSTER_DSP_ROM_SIZE && !std::memcmp(dsp_rom, "\x80\x79", 2) : rom_3453b;
        return dsp_rom && !its_own ? nullptr : new MegahertzBoard(*card, rom, size, dsp_rom, settings);
    }
    const bool v92 = model == COURIER_MODEL_V92;
    if (v92 && !dsp_rom) return nullptr;
    // 2.1.1 and 2.2.05 start their high-memory resident at XMF offset 02f0.
    // The hybrid 2.2.09 uses the later low map despite its version number.
    const bool early_b = v92 && !std::memcmp(rom + 0x402f0, "\x00\xbc\x57\xae\xff\xff\x7a\xae\x00\x00\x41\xbe", 12);
    // The Vi has the same 20 MHz timer count as the 403, but a different
    // board. Identify the December 1995 supervisor by its reset and banner.
    static constexpr char vi[] = "Vi 33600 DSVD ";
    const bool sportster = !v92 && !std::memcmp(rom + size - 8, "\xea\xb7\x11\x01\xfc", 5) &&
        std::search(rom, rom + size, vi, vi + sizeof vi - 1) != rom + size;
    // The Vi can take two packed mask ROMs, modem first, voice second.
    const bool separate_audio = sportster && dsp_size == 2 * COURIER_DSP_ROM_SIZE;
    if (separate_audio && (!dsp_rom || std::memcmp(dsp_rom + COURIER_DSP_ROM_SIZE, "\x80\x79", 2))) return nullptr;
    const size_t expected = v92 && !early_b ? COURIER_V92_DSP_ROM_SIZE : COURIER_DSP_ROM_SIZE;
    if (dsp_rom && ((!separate_audio && dsp_size != expected) || dsp_rom[0] != 0x80 || dsp_rom[1] != 0x79)) return nullptr;
    // The 403 also has 8K words, but its loader speaks a different protocol.
    if (early_b && !rom_3453b) return nullptr;
    auto modem = std::make_unique<Board>(model, board_id & 15);
    if (v92) {
        modem->flash.data.assign(rom, rom + size);
        uint8_t *stored = modem->flash.data.data() + Flash::SETTINGS;
        if (settings) std::memcpy(stored, settings, COURIER_V92_SETTINGS_SIZE);
        else if (!courier_settings_valid(stored, COURIER_V92_SETTINGS_SIZE)) courier_settings_factory(stored, COURIER_V92_SETTINGS_SIZE);
        // By the parts read on two boards.
        modem->flash.maker = 0xc2;
        modem->flash.device = 0x22d6;
        modem->identity.resize(Board::PAGE);
        for (uint32_t a = 0; a < Board::PAGE; a += 2) {
            modem->identity[a] = uint8_t(modem->flash.identity(a));
            modem->identity[a + 1] = uint8_t(modem->flash.identity(a) >> 8);
        }
    } else {
        std::memcpy(modem->memory.data() + ROM_BASE, rom, size);
        std::memcpy(modem->eeprom.data.data(), settings ? settings : FACTORY_SETTINGS, COURIER_SETTINGS_SIZE);
        if (sportster) vi_settings(modem->eeprom.data.data());
    }
    if (dsp_rom) modem->dsp = std::make_unique<SignalProcessor>(dsp_rom, v92, early_b, modem->pcmcia);
    modem->sportster = sportster;
    if (modem->sportster && dsp_rom) {
        const auto *voice_rom = separate_audio ? dsp_rom + COURIER_DSP_ROM_SIZE : dsp_rom;
        modem->audio = std::make_unique<SignalProcessor>(voice_rom, false, false);
        modem->audio->voice_codec = true;
        modem->audio->protect_voice_predictor(true);
    }
    modem->reset();
    return modem.release();
}
void courier_free(courier_t *m) { delete m; }
void courier_reset(courier_t *m) { m->reset(); }
void courier_run(courier_t *m, uint32_t us) { m->run_for(us); }

void courier_set_line(courier_t *m, uint32_t baud, int data, int parity, int stop) {
    if (baud) m->format(baud, std::clamp(data, 5, 8), char(parity), std::clamp(stop, 1, 2));
}
void courier_set_signals(courier_t *m, unsigned signals) { m->set_signals(signals); }
void courier_set_switches(courier_t *m, unsigned switches) { m->set_switches(switches); }
size_t courier_write(courier_t *m, const uint8_t *data, size_t size) {
    auto &q = m->sending();
    size = std::min(size, BUFFER - std::min(BUFFER, q.size()));
    q.insert(q.end(), data, data + size);
    return size;
}
size_t courier_read(courier_t *m, uint8_t *data, size_t size) { return take(m->received(), data, size); }
static size_t queue_pcm(Telephone *device, const int16_t *samples, size_t count) {
    auto &q = device->line_in;
    count = std::min(count, COURIER_LINE_RATE - std::min<size_t>(COURIER_LINE_RATE, q.size()));
    q.insert(q.end(), samples, samples + count);
    return count;
}
size_t courier_line_write(courier_t *m, const int16_t *samples, size_t count) {
    return m->telephone() ? queue_pcm(m->telephone(), samples, count) : count;
}
void courier_set_handset(courier_t *m, int lifted) { m->handset(lifted != 0); }
void courier_set_voice_stability(courier_t *m, int enabled) {
    if (auto *voice = m->voice()) voice->protect_voice_predictor(enabled != 0);
}
void courier_set_voice_echo_cancellation(courier_t *m, int enabled) {
    if (auto *voice = m->voice()) voice->use_firmware_echo(enabled != 0);
}
static Telephone *local_audio(courier_t *m) { return m->voice() ? m->voice() : m->local(); }
size_t courier_voice_write(courier_t *m, const int16_t *samples, size_t count) {
    Telephone *local = local_audio(m);
    return local ? queue_pcm(local, samples, count) : 0;
}
size_t courier_voice_read(courier_t *m, int16_t *s, size_t n) {
    Telephone *local = local_audio(m);
    return local ? take(local->line_out, s, n) : 0;
}
unsigned courier_voice_rate(courier_t *m) { return m->voice() ? m->voice()->sample_rate() : m->local() ? COURIER_LINE_RATE : 0; }
size_t courier_line_read(courier_t *m, int16_t *s, size_t n) { return m->telephone() ? take(m->telephone()->line_out, s, n) : 0; }
size_t courier_speaker_read(courier_t *m, int16_t *s, size_t n) { return m->telephone() ? take(m->telephone()->speaker_out, s, n) : 0; }
int courier_off_hook(const courier_t *m) { return m->off_hook(); }
void courier_set_ring(courier_t *m, int ringing) { m->ring(ringing); }
void courier_set_buttons(courier_t *m, unsigned pressed) { m->buttons(pressed); }
int courier_set_cable(courier_t *m, int cable) { return m->cable(cable) ? 0 : -1; }

int courier_isdn_call(courier_t *m, courier_isdn_call_t *call) {
    static_assert(COURIER_CALL_NONE == IsdnExchange::NONE && COURIER_CALL_OFFERED == IsdnExchange::OFFERED &&
                  COURIER_CALL_RINGING == IsdnExchange::RINGING && COURIER_CALL_DIALLED == IsdnExchange::DIALLED &&
                  COURIER_CALL_CONNECTING == IsdnExchange::CONNECTING && COURIER_CALL_ACTIVE == IsdnExchange::ACTIVE &&
                  COURIER_CALL_CLEARING == IsdnExchange::CLEARING);
    const IsdnExchange *x = m->exchange();
    if (call) *call = {};
    if (!x) return COURIER_CALL_NONE;
    if (call) {
        x->number().copy(call->number, sizeof call->number - 1);
        call->bearer = x->bearer();
        call->cause = x->cause();
        const auto &how = x->compatibility();
        call->compatibility_size = std::min(how.size(), sizeof call->compatibility);
        std::copy_n(how.begin(), call->compatibility_size, call->compatibility);
    }
    return x->call();
}
int courier_isdn_offer(courier_t *m, const char *from, const courier_isdn_call_t *call) {
    IsdnExchange *x = m->exchange();
    if (!x || call->compatibility_size > sizeof call->compatibility) return -1;
    // The network knows the line's number. With a 5ESS a modem that was told its own
    // takes no call that is not for it.
    std::string to(call->number, std::find(call->number, std::end(call->number), 0));
    if (to.empty()) to = courier_board::imodem_number(m->settings());
    // The line is of the kind that the modem has been set for.
    const int type = courier_settings_get(m->settings(), COURIER_IMODEM_SETTINGS_SIZE, "*W");
    const auto kind = type == 5 ? IsdnExchange::GERMAN : type >= 4 ? IsdnExchange::EUROPEAN : IsdnExchange::AMERICAN;
    return x->offer(from ? from : "", to, call->bearer, {call->compatibility, call->compatibility + call->compatibility_size}, kind) ? 0 : -1;
}
void courier_isdn_ringing(courier_t *m) { if (m->exchange()) m->exchange()->ringing(); }
void courier_isdn_answer(courier_t *m) { if (m->exchange()) m->exchange()->answer(); }
void courier_isdn_clear(courier_t *m, unsigned cause) { if (m->exchange()) m->exchange()->clear(cause); }
size_t courier_isdn_write(courier_t *m, const uint8_t *octets, size_t count) {
    IsdnExchange *x = m->exchange();
    if (!x || x->call() != IsdnExchange::ACTIVE) return count;
    count = std::min(count, COURIER_LINE_RATE - std::min<size_t>(COURIER_LINE_RATE, x->unheard()));
    for (size_t i = 0; i < count; ++i) x->hear(octets[i]);
    return count;
}
size_t courier_isdn_read(courier_t *m, uint8_t *octets, size_t count) {
    size_t n = 0;
    while (m->exchange() && n < count && m->exchange()->said(octets[n])) ++n;
    return n;
}

unsigned courier_lamps(const courier_t *m) { return m->lamps(); }
unsigned courier_status(const courier_t *m) { return m->status(); }
const uint8_t *courier_settings(const courier_t *m) { return m->settings(); }
void courier_stats(const courier_t *m, courier_stats_t *s) {
    *s = {};
    m->stats(*s);
}
const uint8_t *courier_rom(const courier_t *m, uint64_t *changes) {
    uint64_t count;
    const uint8_t *image = m->rom(count);
    if (changes) *changes = count;
    return image;
}
const uint8_t *courier_messages(const courier_t *m, uint64_t *changes) {
    uint64_t count = 0;
    const uint8_t *stored = const_cast<courier_t *>(m)->messages(count);
    if (changes) *changes = count;
    return stored;
}
int courier_set_messages(courier_t *m, const uint8_t *messages, size_t size) {
    uint64_t count;
    uint8_t *stored = m->messages(count);
    if (!stored || !messages || size != COURIER_MESSAGES_SIZE) return -1;
    std::memcpy(stored, messages, size);
    return 0;
}
uint8_t courier_peek(const courier_t *m, uint32_t a) { return m->peek(a & 0xfffff); }
}
