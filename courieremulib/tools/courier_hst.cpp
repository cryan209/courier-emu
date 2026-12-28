// Early Courier 80188 supervisor probe.
#include "../src/hst_supervisor.hpp"

using courier_hst::Hst;

int main(int argc, char **argv) {
    Hst board;
    unsigned period = 0;
    const bool link = argc >= 4 && !std::strcmp(argv[3], "--dsp-link");
    if (argc == 3 || link) {
        const auto end = argv[2] + std::strlen(argv[2]);
        const auto parsed = std::from_chars(argv[2], end, period);
        if (parsed.ec != std::errc{} || parsed.ptr != end || period < 12) {
            std::fprintf(stderr, "INT0 period must be at least 12 clocks\n");
            return 2;
        }
    }
    if ((argc != 2 && argc != 3 && !link) || !board.load(argv[1])) {
        std::fprintf(stderr, "usage: courier_hst SUPERVISOR_ROM [INT0_CLOCKS [--dsp-link [COMMAND...]]] (64 KiB U15 or SUP0305)\n");
        return 2;
    }
    unsigned tail_steps = 300000;
    int start = 4;
    if (link && argc >= 5 && !std::strcmp(argv[4], "--tail-steps")) {
        if (argc < 6) return 2;
        const auto end = argv[5] + std::strlen(argv[5]);
        const auto parsed = std::from_chars(argv[5], end, tail_steps);
        if (parsed.ec != std::errc{} || parsed.ptr != end || tail_steps < 300000 ||
            tail_steps > 50000000) {
            std::fprintf(stderr, "Invalid tail instruction budget\n");
            return 2;
        }
        start = 6;
    }
    if (link && start < argc && !std::strcmp(argv[start], "--v21-send")) {
        if (++start >= argc || !*argv[start]) return 2;
        board.v21_tx = argv[start++];
    }
    return board.run(period, link, link ? argc - start : 0,
                     link ? argv + start : nullptr, tail_steps);
}
