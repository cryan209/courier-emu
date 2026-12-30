// Loops that wait for a mailbox flag are skipped over in whole passes. Nothing
// may show it: the same program runs here with and without that, in slices of
// all sizes, while the flag comes and goes.
#include <cstdint>
#include <cstdio>
#include <vector>

#include "c5x_core.h"

using courier::C5xCore;

static bool same(const std::vector<uint16_t> &program, bool &skipped) {
    uint16_t flags = 0, line[1] = {};
    C5xCore cores[2];
    std::vector<uint16_t> rom(0x2000);
    std::copy(program.begin(), program.end(), rom.begin() + 0x30);
    rom[0] = 0x7980, rom[1] = 0x30;  // B 0030h
    for (int i = 0; i < 2; ++i) {
        cores[i].load_rom(rom.data(), rom.size());
        cores[i].set_io_callbacks([&flags](uint16_t port) { return port == 0x57 ? flags : uint16_t(0xffff); },
                                  [](uint16_t, uint16_t) {});
        cores[i].set_mpmc_pin(0);
        cores[i].reset();
        cores[i].configure_line_frame_interrupt(5, 0x0200);
    }
    cores[1].set_poll_ports(0x56);
    uint32_t random = 1;
    for (int slice = 0; slice < 20000; ++slice) {
        random = random * 1103515245 + 12345;
        flags = (random >> 16) % 7 ? 0 : 0x0001;
        for (auto &core : cores) {
            core.run_cycles((random >> 20) % (slice % 10 ? 60 : 4000) + 1);
            core.queue_line_rx(line, 1);
        }
        const auto a = cores[0].state(), b = cores[1].state();
        if (a.pc != b.pc || a.acc != b.acc || a.accb != b.accb || a.cycles != b.cycles
                || a.instructions != b.instructions || a.ar != b.ar || cores[0].data(0x100) != cores[1].data(0x100)) {
            std::printf("slice %d: pc %04x and %04x, cycles %llu and %llu\n", slice, a.pc, b.pc,
                        (unsigned long long)a.cycles, (unsigned long long)b.cycles);
            return false;
        }
    }
    // The reads of the port are the ones that were left out.
    skipped = cores[1].io_event_total() < cores[0].io_event_total() / 2;
    return true;
}

int main() {
    const std::vector<std::vector<uint16_t>> programs = {
        // LDP #2 / IN @5b,57 / BIT @5b,0 / BCND the IN,NTC / LACC @0 / ADD #1 / SACL @0 / B the IN
        {0xbc02, 0xaf5b, 0x0057, 0x4f5b, 0xe200, 0x0031, 0x1000, 0xb801, 0x9000, 0x7980, 0x0031},
        // LDP #2 / LAMM 56 / SACB / LAMM 57 / ANDB / AND #1 / XOR #1 / BCND the LAMM,NEQ / LACC @0 / ADD #1 / SACL @0 / B the LAMM
        {0xbc02, 0x0856, 0xbe1e, 0x0857, 0xbe12, 0xbfb0, 0x0001, 0xbfd0, 0x0001, 0xe308, 0x0031, 0x1000, 0xb801, 0x9000, 0x7980, 0x0031},
    };
    for (const auto &program : programs) {
        bool skipped = false;
        if (!same(program, skipped)) return 1;
        if (!skipped) { std::puts("nothing was skipped"); return 1; }
    }
    return 0;
}
