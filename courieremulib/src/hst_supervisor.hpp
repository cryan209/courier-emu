#pragma once
// Early Courier 80188 supervisor with a stepwise host-frame interface.
#include "eb186.hpp"
#include "i186.hpp"
#include <array>
#include <charconv>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <functional>
#include <utility>
#include <map>
#include <string>

namespace courier_hst {
class Hst {
    using Cpu = courier_board::I186<Hst>;
    Cpu cpu{*this};
    courier_board::Timers timers;
    courier_board::Interrupts irq;
    std::array<uint8_t, 65536> rom{};
    std::array<uint8_t, 32768> ram{};
    uint16_t regs[128]{};
    unsigned ram_size = 0;
    bool mapped = false;
    uint8_t reply_pending = 0;
    bool nibble_pending = false;
    unsigned data_left = 0, data_read = 0, idle_nibbles = 0;
    // 34h and 35h transfer the 512-byte profile. The eight bytes from 38h
    // are a separate IOP identity block and must not alias the settings.
    std::array<uint8_t, 512> profile{}, staging{};
    size_t writing = 0;
    bool reading_profile = false, saved = false, command_done = false;

    std::function<int(uint16_t)> native_exchange;
    FILE* log = stdout;
    bool load_profile() {
        if (native_exchange) return true;
        std::puts("@profile");
        std::fflush(stdout);
        char line[1026];
        if (!std::fgets(line, sizeof line, stdin) || std::strlen(line) != 1025 || line[1024] != '\n') return false;
        const char *p = line;
        for (auto &byte : profile) {
            const auto parsed = std::from_chars(p, p + 2, byte, 16);
            if (parsed.ec != std::errc{} || parsed.ptr != p + 2) return false;
            p += 2;
        }
        return true;
    }
    bool coupled = false, dte_ready = false, collecting = false;
    std::string serial_in, serial_out;
    std::string hst_tx, hst_rx;
    size_t hst_sent = 0;
    bool hst_capture = false;
    unsigned first_tx_step = 0, last_rx_step = 0;
    unsigned hst_interval = 1;
    bool hst_ready = false, hst_pending = false, hst_paused = false;
    size_t received = 0;
    uint16_t to_dsp = 0x7f3f, from_dsp = 0x3f7f;

    // One latched command/reply per external frame. Only the optional Python
    // driver speaks this protocol; ordinary probe runs never wait for stdin.
    bool exchange() {
        if (native_exchange) {
            const auto word = to_dsp;
            to_dsp = 0x7f3f;
            const int reply = native_exchange(word);
            if (reply < 0 || reply > 0xffff || (reply & 0xc080)) return false;
            from_dsp = uint16_t(reply);
            return true;
        }
        std::printf("@%04x\n", to_dsp);
        std::fflush(stdout);
        to_dsp = 0x7f3f;
        char line[16];
        if (!std::fgets(line, sizeof line, stdin)) return false;
        const auto parsed = std::from_chars(line, line + std::strlen(line), from_dsp, 16);
        return parsed.ec == std::errc{} && *parsed.ptr == '\n' && !(from_dsp & 0xc080);
    }
    struct Port { unsigned reads = 0, writes = 0; uint16_t last = 0, read_ip = 0; };
    std::map<uint16_t, Port> ports;

    // Both ROMs use the original 80188 peripheral offsets, 20h above the
    // corresponding timer and interrupt registers on the later EB board.
    uint16_t peripheral(unsigned offset) {
        if (offset >= 0x50 && offset <= 0x66) return timers.read(offset - 0x20);
        if (offset >= 0x22 && offset <= 0x3e) return irq.read(offset - 0x20);
        return regs[offset / 2];
    }
    void peripheral(unsigned offset, uint16_t value) {
        if (offset >= 0x50 && offset <= 0x66) timers.write(offset - 0x20, value);
        else if (offset >= 0x22 && offset <= 0x3e) irq.write(offset - 0x20, value);
        else regs[offset / 2] = value;
        if (offset == 0xfe) mapped = value == 0x30ff;
    }
    void put_line(const char* s) { std::fputs(s, log); std::fputc('\n', log); }
    unsigned int0_period = 0, tail_steps = 0, steps = 0, interrupts = 0;
    unsigned next_command = 1700000, limit = 0;
    uint64_t next_edge = 0;
    int command_count = 0, started = 0, result = 2;
    char** commands = nullptr;
    bool diagnostic = false, done = false, online = false;
public:
    void set_native_link(std::function<int(uint16_t)> link,
                         const std::array<uint8_t, 512>& settings, FILE* output) {
        native_exchange = std::move(link);
        profile = settings;
        log = output;
    }
    bool finished() const { return done; }
    bool connected() const { return online; }
    std::string connect_result() const {
        std::string report;
        for (unsigned char c : serial_out) report.push_back(char(c & 0x7f));
        size_t begin=0; std::string result;
        while(begin<report.size()) {
            auto end=report.find_first_of("\r\n",begin);
            auto line=report.substr(begin,end==std::string::npos?end:end-begin);
            if(line=="CONNECT" || line.compare(0,8,"CONNECT ")==0) result=line;
            if(end==std::string::npos)break;
            begin=end+1;
        }
        return result;
    }
    int status() const { return result; }
    void set_hst_payload(std::string bytes, unsigned baud = 4800, bool receive_only = false) {
        hst_tx = std::move(bytes);
        hst_capture = receive_only || !hst_tx.empty();
        // 12 clocks/step, 10 serial bits per character.
        const unsigned ticks = 12 * baud;
        hst_interval = ticks ? unsigned((uint64_t(clock_hz) * 10 + ticks / 2) / ticks) : 1;
        if (!hst_interval) hst_interval = 1;
    }
    const std::string& hst_payload() const { return hst_rx; }
    size_t hst_transmitted() const { return hst_sent; }
    unsigned first_tx() const { return first_tx_step; }
    unsigned last_rx() const { return last_rx_step; }
    // SUP0305 measures its clock at boot, and runs at 10, 12.5 or 16 MHz.
    // Set it before set_hst_payload() and begin().
    unsigned clock_hz = 10000000;
    double step_seconds() const { return 12.0 / clock_hz; }
    unsigned message_period() const { return (clock_hz + 1200) / 2400; }
    std::string v21_tx, v21_rx;
    // 2400 IOP exchanges/s, eight polls per 300-baud bit. Allow both
    // controllers to finish training before starting the UART.
    static constexpr unsigned lead_marks = 12000;
    bool load(const char *path) {
        std::ifstream file(path, std::ios::binary);
        if (!file.read(reinterpret_cast<char *>(rom.data()), rom.size()) || file.peek() != EOF) return false;
        // The reset stubs set UMCS and jump to F000:01BC or F000:02C0.
        if (std::memcmp(rom.data() + 0xfff0, "\xfa\xba\xa0\xff\xb8\x3c\xf0\xef\xea", 9)) return false;
        const auto *tail = rom.data() + 0xfff9;
        if (!std::memcmp(tail, "\xbc\x01\x00\xf0\x02\x00\x00", 7)) ram_size = 8192;
        else if (!std::memcmp(tail, "\xc0\x02\x00\xf0\x03\x00\x00", 7)) ram_size = 32768;
        else return false;
        return true;
    }
    uint8_t read8(uint32_t a) {
        a &= 0xfffff;
        if (a >= 0xf0000) return rom[a - 0xf0000];
        if (mapped && (a >> 8) == 0xff) return uint8_t(peripheral(a & 0xfe) >> (8 * (a & 1)));
        return a < ram_size ? ram[a] : 0xff;
    }
    uint16_t read16(uint32_t a) {
        if (mapped && (a >> 8) == 0xff && !(a & 1)) return peripheral(a & 0xff);
        const auto lo = read8(a);
        return uint16_t(lo | read8(a + 1) << 8);
    }
    void write8(uint32_t a, uint8_t v) {
        a &= 0xfffff;
        if (mapped && (a >> 8) == 0xff) {
            const unsigned shift = 8 * (a & 1);
            peripheral(a & 0xfe, uint16_t((peripheral(a & 0xfe) & ~(255 << shift)) | v << shift));
        } else if (a < ram_size) ram[a] = v;
    }
    void write16(uint32_t a, uint16_t v) {
        if (mapped && (a >> 8) == 0xff && !(a & 1)) peripheral(a & 0xff, v);
        else { write8(a, uint8_t(v)); write8(a + 1, uint8_t(v >> 8)); }
    }
    uint16_t in(uint16_t p, int width) {
        if (!mapped && p >= 0xff00) return peripheral(p & 0xfe);
        auto &port = ports[p];
        ++port.reads;
        port.read_ip = cpu.ip;
        if (coupled && p < 2) return uint8_t(from_dsp >> (8 * p));
        // Host port: bit 0 busy, bit 1 reply ready. The startup request is
        // 01; the supervisor's own reply-01 handler sets its ready flag.
        if (p == 0x81) return reply_pending || nibble_pending || data_left || dte_ready ? 2 : 0;
        if (p == 0x80 && reply_pending) {
            const uint8_t value = reply_pending;
            reply_pending = 0;
            return value;
        }
        if (p == 0x80 && nibble_pending) {
            nibble_pending = false;
            if (!v21_tx.empty() && idle_nibbles > lead_marks) {
                const unsigned bit = (idle_nibbles - lead_marks - 1) / 8;
                if (bit / 12 < v21_tx.size()) {
                    // Start, eight data bits LSB first, stop and two idle marks.
                    const unsigned frame = 0xe00 | (uint8_t(v21_tx[bit / 12]) << 1);
                    return (frame >> (bit % 12)) & 1 ? 0x4f : 0x40;
                }
            }
            return 0x4f;
        }
        if (p == 0x80 && data_left) {
            ++data_read;
            if (!--data_left) irq.pin(courier_board::Interrupts::INT1, false);
            return reading_profile ? profile[profile.size() - 1 - data_left] : 0xff;
        }
        if (p == 0x80 && dte_ready) {
            dte_ready = false;
            irq.pin(courier_board::Interrupts::INT1, false);
            if (hst_pending) {
                hst_pending = false;
                if (!hst_sent) first_tx_step = steps;
                return uint8_t(hst_tx[hst_sent++]);
            }
            if (!collecting) { collecting = true; return 0x30; }
            return uint8_t(serial_in[received++]);
        }
        return width == 1 ? 0xff : 0xffff;
    }
    void out(uint16_t p, uint16_t value, int) {
        if (!mapped && p >= 0xff00) { peripheral(p & 0xfe, value); return; }
        auto &port = ports[p];
        ++port.writes;
        port.last = value;
        if (coupled && p == 2 && !(value & 0x40)) to_dsp = value;
        if (p != 0x80) return;
        // Timer 0's alternating output selects data (low) or control (high).
        if (!(timers.read(0x36) & courier_board::Timers::RIU)) {
            // 0DC6h sends four 128-byte blocks, including the firmware's
            // checksum, and waits for control 37h before exiting write mode.
            if (writing) {
                staging[staging.size() - writing] = uint8_t(value);
                if (!--writing) {
                    profile = staging;
                    saved = true;
                    reply_pending = 0x37;
                }
                return;
            }
            // SUP0305's online ring at 1800h is drained by OUT 80h at
            // 1022h. All eight bits, including a zero byte, are payload.
            if (hst_capture && cpu.ip == 0x1024) {
                hst_rx.push_back(char(value));
                last_rx_step = steps;
                if (hst_rx.size() == 1 || hst_rx.size() % 1024 == 0)
                    std::fprintf(log, "DTE RX %zu step %u\n", hst_rx.size(), steps);
                return;
            }
            // SUP0305 sends a NUL to drain the host data queue (0EC3h).
            // Its 33h control handler at AE4Dh signals completion.
            if (coupled && !value) {
                reply_pending = 0x33;
                if (!hst_tx.empty())
                    hst_ready = connect_result().find("/HST/") != std::string::npos;
            }
            else serial_out.push_back(char(value));
            return;
        }
        // In the data-pump nibble ISR (F000:0760), FB0 sends F0h|RX
        // to the IOP and FD0 waits for a 40h..4Fh transmit nibble. The
        // idle DTE sends marks (1111), not an invented carrier status.
        // Keep this exchange synchronous; no INT1 data-lane assertion.
        if (coupled && cpu.ip == 0x0fcc && (value & 0xf0) == 0xf0) {
            // Data and control events use different slots: in particular
            // a pending 33h output-drain acknowledgement must be delivered
            // before the 4Fh mark response, as FD0's receive loop handles
            // other control events until it finds the expected nibble.
            nibble_pending = true;
            if (!v21_tx.empty()) v21_rx.push_back('0' + (value & 1));
            ++idle_nibbles;
            return;
        }
        if (port.writes <= 16 || collecting) std::fprintf(log, "host command %02x at %04x\n", value, cpu.ip);
        // With &H1 the input ring's high/low water handlers at 29CFh
        // and 2D49h send C5h (stop) and C4h (resume) to the IOP.
        if (value == 0xc5 || value == 0xc4) hst_paused = value == 0xc5;
        if (value == 1) reply_pending = 1;
        if (coupled && value == 0x35) writing = staging.size();
        if (value == 0x32) writing = 0;
        if (value == 0x31 && collecting && received == serial_in.size()) command_done = true;
        // The receive loop distinguishes data from control with INT1's
        // request bit. Command 34 reads the profile; 38 reads eight bytes.
        if (value == 0x34 || value == 0x38) {
            reading_profile = coupled && value == 0x34;
            data_left = value == 0x38 ? 8 : ram_size == 8192 ? 128 : 512;
            irq.pin(courier_board::Interrupts::INT1, true);
        }
    }
    int begin(unsigned period, bool link, int count, char **cmds, unsigned tail) {
        int0_period = period; command_count = count; commands = cmds; tail_steps = tail;
        started = 0; steps = 0; interrupts = 0; diagnostic = done = online = false;
        next_command = unsigned(uint64_t(1700000) * clock_hz / 10000000); limit = next_command + tail_steps; next_edge = int0_period;
        for (int i = 0; i < command_count; ++i) {
            if (std::strncmp(commands[i], "AT", 2) || std::strlen(commands[i]) > 42) {
                std::fprintf(stderr, "expected an AT command\n");
                return 2;
            }
        }
        if (link && ram_size != 32768) {
            std::fprintf(stderr, "DSP0529 requires SUP0305\n");
            return 2;
        }
        coupled = link;
        if (coupled && !load_profile()) {
            std::fprintf(stderr, "Expected a 512-byte profile from the DSP driver\n");
            return 2;
        }
        cpu.reset();
        timers.reset(0);
        irq.reset();
        return 0;
    }
    // Execute until one external host frame has been exchanged or the probe
    // terminates. This allows a single-threaded pair to alternate boards.
    void advance() {
        if (done) return;
        // Approximate 12 clocks per instruction on the 8-bit bus. The host
        // strobe code allows three CLKOUT/4 ticks between a word store and
        // the following timer read. This is not cycle-accurate.
        for (; steps < limit && !cpu.faults; ++steps) {
            bool frame = false;
            const uint64_t now = uint64_t(steps) * 12;
            const unsigned events = timers.advance(now);
            if (command_done && started < command_count) {
                // Control 31h returns the IOP to command mode. Allow the
                // supervisor to finish draining its control queue first.
                command_done = collecting = false;
                next_command = steps + 10000;
                limit = next_command + tail_steps;
            }
            if (steps == next_command && started < command_count) {
                // AT is control 30h (AE20h), followed by body + NUL (AE64h).
                serial_in = std::string(commands[started++] + 2) + '\0';
                received = 0;
            }
            if (steps >= next_command && steps % 1000 == 0 && received < serial_in.size()
                    && !dte_ready && !reply_pending && !data_left) {
                dte_ready = true;
                irq.pin(courier_board::Interrupts::INT1, collecting);
            }
            // Wait for the ROM to select its online input handler (298Fh).
            // The same data strobe as the command body dispatches via 10AAh.
            if (hst_ready && !hst_paused && hst_sent < hst_tx.size() && steps % hst_interval == 0 &&
                !dte_ready && !reply_pending && !data_left && !command_done &&
                read16(0xe2) == 0x298f) {
                hst_pending = dte_ready = true;
                irq.pin(courier_board::Interrupts::INT1, true);
            }
            // Optional external clock, with one DSP word per edge when coupled.
            if (int0_period && now >= next_edge) {
                if (coupled && mapped && !exchange()) {
                    std::fprintf(stderr, "DSP link closed or invalid reply\n");
                    done = true; result = 2; return;
                }
                frame = coupled && mapped;
                irq.pin(courier_board::Interrupts::INT0, false);
                irq.pin(courier_board::Interrupts::INT0, true);
                next_edge += int0_period;
            }
            for (int n = 0; n < 3; ++n) if (events & (1 << n)) irq.timer(n);
            if ((cpu.f & Cpu::IF) && !cpu.shadow && irq.pending()) {
                cpu.interrupt(irq.acknowledge());
                ++interrupts;
            }
            // SUP0305 enters this diagnostic loop with its error code in AX.
            if (ram_size == 32768 && cpu.s[Cpu::CS] == 0xf000 && cpu.ip == 0x0b34) {
                std::fprintf(log, "SUP0305 diagnostic at F000:0B34, AX=%04x\n", cpu.r[Cpu::AX]);
                diagnostic = true;
                break;
            }
            if (!cpu.halted) cpu.step();
            if (frame) { ++steps; return; }
        }
        finish();
    }
    void finish() {
        done = true;
        std::fprintf(log, "%s: %u KiB RAM, %u steps, PC %04x:%04x, %u interrupts, %llu faults\n",
                    ram_size == 8192 ? "HST/V.32 U15" : "Dual Standard SUP0305", ram_size / 1024,
                    steps, cpu.s[Cpu::CS], cpu.ip, interrupts, (unsigned long long)cpu.faults);
        std::fprintf(log, "host data bytes read: %u\n", data_read);
        for (const auto &[p, port] : ports)
            std::fprintf(log, "%04x: %u reads (last return IP %04x), %u writes (last %04x)\n",
                        p, port.reads, port.read_ip, port.writes, port.last);
        if (coupled) {
            std::fprintf(log, "SUP0305: DSP ID %02x, checksum words %04x %04x\n",
                        ram[0xef], read16(0xf2), read16(0xf0));
            if (saved) {
                std::fprintf(log, "@saved ");
                for (uint8_t byte : profile) std::fprintf(log, "%02x", byte);
                put_line("");
            }
            std::fprintf(log, "Host data: %d commands started, %zu reply bytes, %u idle DTE nibbles\n", started, serial_out.size(), idle_nibbles);
            if (!v21_tx.empty()) std::fprintf(log, "IOP RX bits: %s\n", v21_rx.c_str());
            if (!serial_out.empty()) {
                std::fprintf(log, "DTE reply: ");
                for (unsigned char c : serial_out) {
                    c &= 0x7f;
                    if (c == '\r' || c == '\n' || (c >= 32 && c < 127)) std::fputc(c, log);
                }
                put_line("");
            }
        }
        // CONNECT is not command-mode completion (31h): the original
        // modem stays online servicing the data ISR. A genuine CONNECT
        // line plus completed DTE nibble polling is a distinct successful
        // outcome for this finite probe, unless it subsequently hangs up.
        std::string report;
        for (unsigned char byte : serial_out) report.push_back(char(byte & 0x7f));
        online = false;
        for (size_t pos = 0; pos < report.size();) {
            const size_t end = report.find_first_of("\r\n", pos);
            const std::string line = report.substr(pos, end == std::string::npos ? end : end - pos);
            if (line == "CONNECT" || line.compare(0, 8, "CONNECT ") == 0) online = true;
            if (line == "NO CARRIER" || line == "NO ANSWER") online = false;
            if (end == std::string::npos) break;
            pos = end + 1;
        }
        online = online && (idle_nibbles || (hst_capture && (hst_sent || !hst_rx.empty())));
        result = diagnostic || cpu.faults || !mapped || !interrupts || data_read < 8 ||
               (coupled && !ram[0xef]) || writing || started != command_count ||
               (command_count && !command_done && !online) ? 1 : 0;
    }
    int run(unsigned period, bool link, int count, char **cmds, unsigned tail) {
        const int init = begin(period, link, count, cmds, tail);
        if (init) return init;
        while (!done) advance();
        return result;
    }
};
}

