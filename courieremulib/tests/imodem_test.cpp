// Boots an I-modem and talks to it, and is the network it is on.   imodem_test ROM DSP_ROM
#include <cstdio>
#include <cstring>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

#include "courieremulib.h"

static int failures = 0;
static void check(bool ok, const std::string &what, const std::string &got = "") {
    std::printf("%s %s\n", ok ? "ok  " : "FAIL", what.c_str());
    if (!ok) { ++failures; if (!got.empty()) std::printf("     got: %s\n", got.c_str()); }
}
static std::string listen(courier_t *m, int ms) {
    std::string text;
    uint8_t b[256];
    for (int quiet = 0, all = 0; quiet < ms && all < 20000; ++quiet, ++all) {
        courier_run(m, 1000);
        for (size_t n; (n = courier_read(m, b, sizeof b)); quiet = 0)
            for (size_t i = 0; i < n; ++i) text += char(b[i] & 0x7f);
    }
    return text;
}
static std::string say(courier_t *m, const std::string &command, int quiet = 700) {
    const std::string line = command + "\r";
    courier_write(m, reinterpret_cast<const uint8_t *>(line.data()), line.size());
    return listen(m, quiet);
}
static bool has(const std::string &text, const char *part) { return text.find(part) != std::string::npos; }
// Until the call is in this state, or not within so long.
static bool wait(courier_t *m, int state, int ms) {
    while (ms-- && courier_isdn_call(m, nullptr) != state) courier_run(m, 1000);
    return courier_isdn_call(m, nullptr) == state;
}

int main(int argc, char **argv) {
    if (argc != 3) { std::fprintf(stderr, "usage: imodem_test ROM DSP_ROM\n"); return 2; }
    const auto load = [](const char *path) {
        std::ifstream file(path, std::ios::binary);
        return std::vector<uint8_t>{std::istreambuf_iterator<char>(file), {}};
    };
    const auto rom = load(argv[1]), dsp = load(argv[2]);
    const size_t size = courier_settings_size(COURIER_MODEL_IMODEM);
    const auto make = [&](const uint8_t *settings) {
        courier_t *m = courier_new(rom.data(), rom.size(), dsp.data(), dsp.size(), settings, COURIER_BOARD_EXTERNAL);
        if (!m) { std::fprintf(stderr, "not an I-modem's ROMs\n"); std::exit(2); }
        courier_set_line(m, 115200, 8, 'N', 1);
        courier_set_signals(m, COURIER_DTR | COURIER_RTS);
        return m;
    };

    check(courier_rom_model(rom.data(), rom.size()) == COURIER_MODEL_IMODEM, "it is an I-modem's");
    check(courier_rom_model(rom.data(), rom.size() - 1) == -1, "but not with a byte missing");
    check(!courier_new(rom.data(), rom.size(), nullptr, 0, nullptr, 0), "it is refused without a DSP");
    char name[COURIER_COUNTRY_LENGTH + 1];
    int countries = 0;
    std::string all;
    for (; !courier_rom_country(rom.data(), rom.size(), countries, name); ++countries) all += std::string(name) + ";";
    check(countries == 19 && all.rfind("US/Canada;Japan;Finland;Sweden;UK;", 0) == 0 && has(all, ";France;Germany;International;CTR21;"), "it has its countries", all);

    courier_t *m = make(nullptr);
    listen(m, 3000);
    check(courier_status(m) & COURIER_CTS, "CTS is on");
    check(has(say(m, "AT"), "OK"), "it answers AT");
    std::string got = say(m, "ATI3");
    check(has(got, "I-Modem"), "it says what it is", got);
    got = say(m, "ATX99");
    check(has(got, "ERROR"), "it refuses what it does not know", got);
    static const struct { int baud, data; char parity; } LINES[] = {{300, 8, 'N'}, {2400, 7, 'E'}, {9600, 7, 'O'}, {19200, 8, 'N'}, {57600, 8, 'N'}, {230400, 8, 'N'}, {115200, 8, 'N'}};
    for (const auto &l : LINES) {
        courier_set_line(m, uint32_t(l.baud), l.data, l.parity, 1);
        got = say(m, "ATI3");
        check(has(got, "I-Modem") && has(got, "OK"), "it finds " + std::to_string(l.baud) + " bit/s, " + std::to_string(l.data) + l.parity, got);
    }

    // Only an A changes the speed: the start of a V or an X looks like that of an A at a slower one.
    courier_set_line(m, 2400, 8, 'N', 1);
    say(m, "AT");
    got = say(m, " E1 Q0 V1 X1 S2=43 hpx");
    check(has(got, " E1 Q0 V1 X1 S2=43 hpx"), "it echoes what is no command as it was", got);
    // So does the end of 80 or E0, until enough has followed. With pauses and without.
    for (const int speed : {2400, 57600, 230400}) for (const int pause : {0, 2, 6, 40}) {
        courier_set_line(m, uint32_t(speed), 8, 'N', 1);
        say(m, "AT");
        std::string every, back;
        uint8_t b[256];
        for (int c = 1; c < 256; ++c) {
            const uint8_t byte = uint8_t(c);
            every += char(c);
            courier_write(m, &byte, 1);
            if (!pause) continue;
            courier_run(m, uint32_t((10 + pause) * 1000000 / speed));
            for (size_t n = courier_read(m, b, sizeof b), i = 0; i < n; ++i) back += char(b[i]);
        }
        for (int ms = 0; ms < 1500; ++ms) {
            courier_run(m, 1000);
            for (size_t n = courier_read(m, b, sizeof b), i = 0; i < n; ++i) back += char(b[i]);
        }
        size_t same = 0;
        while (same < back.size() && same < every.size() && back[same] == every[same]) ++same;
        check(back == every, "it echoes every character at " + std::to_string(speed) + ", " + std::to_string(pause) + " bits apart", "the same up to " + std::to_string(same) + " of " + std::to_string(back.size()));
    }
    static const int SPEEDS[] = {1200, 300, 2400, 600, 57600, 38400, 4800, 115200};
    for (const int speed : SPEEDS) {
        courier_set_line(m, uint32_t(speed), 8, 'N', 1);
        for (const char *command : {"ATI3", "ati3"}) {
            got = say(m, command);
            check(has(got, command) && has(got, "I-Modem") && has(got, "OK"), std::string("it finds ") + std::to_string(speed) + " after another speed by " + command, got);
        }
    }

    got = say(m, "ATI7");
    check(has(got, "HST,V32bis,Terbo,V.FC,V34+,x2,V.90"), "it was sold with everything", got);
    got = say(m, "ATI12");
    check(has(got, "National ISDN-1") && !has(got, "Invalid"), "its ISDN settings are complete", got);
    uint64_t before = 0, after = 0;
    courier_rom(m, &before);
    say(m, "ATS0=3&W", 2000);
    say(m, "AT&Z2=5551234", 2000);
    courier_rom(m, &after);
    check(before == after, "storing settings is not a change of the firmware");
    std::vector<uint8_t> kept(courier_settings(m), courier_settings(m) + size);
    check(courier_settings_valid(kept.data(), size) && !courier_settings_valid(std::vector<uint8_t>(size, 0xff).data(), size), "they are told from none");
    check(courier_settings_get(kept.data(), size, "S0") == -1, "most of its settings are not read by name");
    check(courier_settings_get(kept.data(), size, "*W") == 2 && courier_settings_get(kept.data(), size, "COUNTRY") == 0, "but the line and the country are");
    courier_free(m);
    m = make(kept.data());
    listen(m, 3000);
    got = say(m, "ATS0?");
    check(has(got, "003"), "a new one with its settings has S0", got);
    got = say(m, "AT&Z2?");
    check(has(got, "5551234"), "and the number", got);
    say(m, "ATS0=0");

    // The modem calls.
    courier_isdn_call_t call{};
    courier_write(m, reinterpret_cast<const uint8_t *>("ATDT8406\r"), 9);
    check(wait(m, COURIER_CALL_DIALLED, 5000), "it makes a call");
    check(courier_isdn_call(m, &call) == COURIER_CALL_DIALLED && !std::strcmp(call.number, "8406"), "of the number", call.number);
    check(courier_off_hook(m), "and is off hook");
    // It tries again, with another way to use the channel.
    got = "";
    for (int i = 0; i < 4000; ++i) {
        if (courier_isdn_call(m, nullptr) == COURIER_CALL_DIALLED) courier_isdn_clear(m, 17);
        got += listen(m, 1);
    }
    check(has(got, "BUSY") && !has(got, "RINGING"), "it says when it is busy", got);
    check(courier_isdn_call(m, &call) == COURIER_CALL_NONE && call.cause == 17 && !courier_off_hook(m), "and the call is over");

    courier_write(m, reinterpret_cast<const uint8_t *>("ATDT8406\r"), 9);
    wait(m, COURIER_CALL_DIALLED, 5000);
    uint8_t octets[8]{};
    check(courier_isdn_read(m, octets, 8) == 0, "there is no channel before the call is answered");
    courier_isdn_answer(m);
    check(wait(m, COURIER_CALL_ACTIVE, 2000), "the far end answers");
    size_t heard = 0;
    for (int i = 0; i < 500; ++i) {
        courier_isdn_write(m, octets, 8);
        courier_run(m, 1000);
        heard += courier_isdn_read(m, octets, 8);
    }
    check(heard >= 3990 && heard <= 4000, "500 ms are 4000 octets", std::to_string(heard));
    std::vector<uint8_t> many(10000, 0xff);
    check(courier_isdn_write(m, many.data(), many.size()) <= 8000, "it does not keep more than a second");
    courier_set_signals(m, COURIER_RTS);
    check(wait(m, COURIER_CALL_NONE, 3000), "it hangs up when DTR goes off");
    courier_set_signals(m, COURIER_DTR | COURIER_RTS);
    listen(m, 1500);

    // The modem is called.
    courier_isdn_call_t offer{};
    offer.bearer = COURIER_BEARER_AUDIO;
    check(!courier_isdn_offer(m, "5550000", &offer), "it can be called");
    check(courier_isdn_offer(m, "5550000", &offer) == -1, "but not twice");
    got = listen(m, 7000);
    check(has(got, "RING"), "it says RING", got);
    check(courier_isdn_call(m, nullptr) == COURIER_CALL_RINGING, "and is ringing");
    courier_isdn_clear(m, 16);
    check(wait(m, COURIER_CALL_NONE, 3000), "the caller gives up");
    listen(m, 1000);
    courier_isdn_offer(m, nullptr, &offer);
    wait(m, COURIER_CALL_RINGING, 5000);
    courier_write(m, reinterpret_cast<const uint8_t *>("ATA\r"), 4);
    check(wait(m, COURIER_CALL_ACTIVE, 5000), "it answers with ATA");

    courier_isdn_clear(m, 16);
    check(wait(m, COURIER_CALL_NONE, 3000), "and the caller hangs up");
    listen(m, 1500);
    std::strcpy(offer.number, "5551234");
    courier_isdn_offer(m, nullptr, &offer);
    listen(m, 1000);
    check(courier_isdn_call(m, &call) == COURIER_CALL_NONE && call.cause == 88, "it refuses a call to a number that it does not have");
    say(m, "AT*P1=5551234");
    say(m, "AT*P2=5551234&W", 2000);
    say(m, "ATZ!", 5000);
    courier_isdn_offer(m, nullptr, &offer);
    check(wait(m, COURIER_CALL_RINGING, 2000), "and takes it when it does");

    courier_set_switches(m, COURIER_SWITCH_RESULT_CODES);
    courier_reset(m);
    listen(m, 3000);
    check(!has(say(m, "AT"), "OK"), "it takes no commands with that switch open");
    courier_set_switches(m, COURIER_SWITCHES_DEFAULT | COURIER_SWITCH_FACTORY);
    courier_reset(m);
    listen(m, 3000);
    say(m, "AT");
    got = say(m, "ATI4");
    check(has(got, "&B0") && has(got, "&H0"), "it starts from AT&F0 with that one closed", got);
    courier_set_switches(m, COURIER_SWITCHES_DEFAULT);
    courier_isdn_offer(m, nullptr, &offer);
    wait(m, COURIER_CALL_RINGING, 2000);

    courier_reset(m);
    check(courier_isdn_call(m, nullptr) == COURIER_CALL_NONE, "a reset ends the call");
    listen(m, 3500);
    check(has(say(m, "AT"), "OK"), "and it starts again");
    courier_write(m, reinterpret_cast<const uint8_t *>("ATDT8406\r"), 9);
    check(wait(m, COURIER_CALL_DIALLED, 5000), "and can call");

    courier_stats_t s;
    courier_stats(m, &s);
    check(!s.faults && !s.dsp_faults, "neither processor has met an instruction that does not exist");
    courier_free(m);

    // On a European exchange, which it uses only with a country.
    check(!courier_settings_set(kept.data(), size, "*W", 4) && courier_settings_set(kept.data(), size, "*W", 7) == -1, "it can be set for ETSI NET3");
    m = make(kept.data());
    listen(m, 3000);
    check(has(say(m, "ATI12"), "ETSI NET3"), "it says so");
    check(has(say(m, "ATDT8406", 3000), "NO DIAL TONE"), "as an American modem it makes no call there");
    courier_free(m);
    check(!courier_settings_set_country(kept.data(), size, rom.data(), rom.size(), 4) && courier_settings_valid(kept.data(), size), "it can be set for the UK");
    check(courier_settings_set_country(kept.data(), size, rom.data(), rom.size(), countries) == -1, "but not for a country that it does not have");
    m = make(kept.data());
    listen(m, 3000);
    say(m, "AT");
    courier_write(m, reinterpret_cast<const uint8_t *>("ATDT8406\r"), 9);
    check(wait(m, COURIER_CALL_DIALLED, 5000), "then it calls");
    courier_isdn_answer(m);
    check(wait(m, COURIER_CALL_ACTIVE, 2000), "and the far end answers");
    courier_isdn_clear(m, 16);
    check(wait(m, COURIER_CALL_NONE, 3000), "and hangs up");
    listen(m, 1500);
    offer.number[0] = 0;
    check(!courier_isdn_offer(m, nullptr, &offer) && wait(m, COURIER_CALL_RINGING, 5000), "and it takes a modem call");
    courier_free(m);

    // In France it does not acknowledge the answer.
    check(!courier_settings_set(kept.data(), size, "*W", 6) && !courier_settings_set_country(kept.data(), size, rom.data(), rom.size(), 15), "it can be set for France");
    m = make(kept.data());
    listen(m, 3000);
    say(m, "AT");
    courier_write(m, reinterpret_cast<const uint8_t *>("ATDT8406\r"), 9);
    check(wait(m, COURIER_CALL_DIALLED, 5000), "it calls there");
    courier_isdn_answer(m);
    check(wait(m, COURIER_CALL_ACTIVE, 2000), "and has the channel when it is answered");
    courier_free(m);

    // A DMS-100 says that it rings in an element of its own, and Germany's 1TR6 is
    // another protocol. The modem gives a call up within half a second if it is not right.
    for (const int type : {1, 5}) {
        const std::string name = type == 1 ? "a DMS-100: " : "1TR6: ";
        check(!courier_settings_set(kept.data(), size, "*W", type), name + "it can be set");
        m = make(kept.data());
        listen(m, 3000);
        say(m, "AT*V2=2");
        courier_write(m, reinterpret_cast<const uint8_t *>("ATDT8406\r"), 9);
        check(wait(m, COURIER_CALL_DIALLED, 5000), name + "it calls");
        courier_isdn_ringing(m);
        check(has(listen(m, 1000), "RINGING") == (type == 1), name + "it says when it rings, if the network does");
        courier_isdn_answer(m);
        for (int i = 0; i < 1000; ++i) courier_run(m, 1000);
        courier_isdn_call_t made;
        check(courier_isdn_call(m, &made) == COURIER_CALL_ACTIVE, name + "and keeps the call");
        check(!std::strcmp(made.number, "8406") && made.bearer == COURIER_BEARER_DATA && made.compatibility_size > 2 && made.compatibility[2] == 0x21,
              name + "which is V.110 to 8406");
        courier_isdn_clear(m, 17);
        check(wait(m, COURIER_CALL_NONE, 3000), name + "until the far end hangs up");
        courier_free(m);

        m = make(kept.data());
        listen(m, 3000);
        say(m, "AT#CID=1");
        courier_write(m, reinterpret_cast<const uint8_t *>("ATDT8406\r"), 9);
        got = "";
        for (int i = 0; i < 6000 && !has(got, "BUSY"); ++i) {
            if (courier_isdn_call(m, nullptr) == COURIER_CALL_DIALLED) courier_isdn_clear(m, 17);
            got += listen(m, 1);
        }
        check(has(got, "BUSY"), name + "it says when the number is busy", got);
        listen(m, 1500);
        courier_isdn_call_t data{};
        data.bearer = COURIER_BEARER_DATA;
        check(!courier_isdn_offer(m, "8406", &data) && wait(m, COURIER_CALL_RINGING, 5000), name + "it takes a call");
        got = listen(m, 8000);
        check(has(got, "RING") && has(got, "NMBR: 8406"), name + "and rings, and says who calls", got);
        say(m, "ATA");
        check(wait(m, COURIER_CALL_ACTIVE, 5000), name + "and answers");
        courier_free(m);
    }

    std::printf("%d failed\n", failures);
    return failures != 0;
}
