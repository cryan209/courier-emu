// The Megahertz cards, and the external Sportsters, as the library's interface has it.
#pragma once
#include <algorithm>
#include <cstring>
#include <initializer_list>

#include "factory_settings.hpp"
#include "megahertz.hpp"
#include "modem.hpp"

namespace courier_board {

// What a new Sportster's chip holds: V4.3.179 wrote it itself, for AT&F1Y0S0=1&W0&W1. The
// manual has &F1 as what they are sold with, and an answer on the first ring if switch 5
// lets it. The rest is empty, but for the sum at FEh and the word before it.
constexpr uint8_t SPORTSTER_SETTINGS[] = {
    0x00, 0x00, 0x00, 0x01, 0x02, 0x01, 0x04, 0x01, 0x00, 0x0a, 0x03, 0x08, 0x00, 0x01, 0x00, 0x01,
    0x04, 0x01, 0x00, 0x00, 0x00, 0x02, 0x01, 0x05, 0x00, 0x72, 0x2b, 0x01, 0x0a, 0x0d, 0x02, 0x08,
    0x02, 0x3c, 0x0e, 0x06, 0x32, 0x46, 0x00, 0x00, 0x0a, 0x00, 0x13, 0x11, 0x00, 0x05, 0x14, 0x08,
    0x00, 0x0e, 0x80, 0x00, 0x00, 0x02, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x00, 0x01, 0x02, 0x01,
    0x04, 0x01, 0x00, 0x0a, 0x03, 0x08, 0x00, 0x01, 0x00, 0x01, 0x04, 0x01, 0x00, 0x00, 0x00, 0x02,
    0x01, 0x05, 0x00, 0x72, 0x2b, 0x01, 0x0a, 0x0d, 0x02, 0x08, 0x02, 0x3c, 0x0e, 0x06, 0x32, 0x46,
    0x00, 0x00, 0x0a, 0x00, 0x13, 0x11, 0x00, 0x05, 0x14, 0x08, 0x00, 0x0e, 0x80, 0x00, 0x00, 0x02,
    0x00, 0x00, 0x01, 0x00, 0x00, 0x00,
};
constexpr uint8_t SPORTSTER_SUM[] = {0x00, 0x00, 0xd0, 0x43};
// And a new MessagePlus's: 02 00, this twice, and the sum, as 12.1.12 wrote them for
// AT&F0S0=0&W0&W1. It has S0 from here even after AT&F, so a blank chip would make that 255.
constexpr uint8_t MESSAGE_PROFILE[] = {
    0x00, 0x01, 0x02, 0x01, 0x04, 0x01, 0x00, 0x09, 0x01, 0x08, 0x00, 0x00, 0x00, 0x00, 0x04, 0x01,
    0x00, 0x00, 0x00, 0x01, 0x01, 0x05, 0x00, 0x72, 0x2b, 0x00, 0x0a, 0x0d, 0x02, 0x08, 0x02, 0x3c,
    0x0e, 0x06, 0x32, 0x46, 0x00, 0x00, 0x0a, 0x00, 0x13, 0x11, 0x00, 0x05, 0x14, 0x08, 0x00, 0x0e,
    0x80, 0x00, 0x00, 0x02, 0x00, 0x00, 0x01, 0x00, 0x00, 0x04, 0x70, 0x00,
};
constexpr uint8_t MESSAGE_SUM[] = {0x00, 0x00, 0xf0, 0x44};

class MegahertzBoard final : public courier_modem {
public:
    static_assert(COURIER_MEGAHERTZ_ROM_SIZE == Megahertz::XJ5560.flash.size && COURIER_XJ1560_ROM_SIZE == Megahertz::XJ1560.flash.size &&
                  COURIER_MEGAHERTZ_SETTINGS_SIZE == Megahertz::SETTINGS_SIZE && COURIER_SPORTSTER_ROM_SIZE == Megahertz::SPORTSTER.flash.size &&
                  COURIER_SPORTSTER_DSP_ROM_SIZE == Megahertz::SPORTSTER.rom_words * 2 &&
                  COURIER_SPORTSTER_VOICE_ROM_SIZE == Megahertz::SPORTSTER_VOICE.flash.size && COURIER_SPORTSTER_56K_ROM_SIZE == Megahertz::SPORTSTER_56K.flash.size &&
                  COURIER_SPORTSTER_MESSAGE_ROM_SIZE == Megahertz::SPORTSTER_MESSAGE.flash.size && COURIER_MESSAGES_SIZE == AmdFlash::F016.size);

    // It starts with `mar *, ar1` and `ldp #0`, then sets its wait states. The
    // firmware's own file leaves out the empty end of the flash. NULL if not a card's.
    static const Megahertz::Card *recognise(const uint8_t *rom, size_t size) {
        // USRobotics' update for a Sportster is what goes at 4004h, and starts likewise.
        for (const auto *card : {&Megahertz::SPORTSTER_SI, &Megahertz::SPORTSTER, &Megahertz::SPORTSTER_56K, &Megahertz::SPORTSTER_VOICE, &Megahertz::SPORTSTER_MESSAGE}) {
            const size_t start = size == card->flash.size ? UPDATE : 0;
            if (size <= start + 6 || size > card->flash.size || std::memcmp(rom + start, "\x89\x8b\x00\xbc\x2a\xae", 6)) continue;
            if (card->si3034 ? says(rom, size, "DAA FAILURE") : card == &Megahertz::SPORTSTER ? says(rom, size, "33600 FAX EXT)") : card == &Megahertz::SPORTSTER_MESSAGE ? says(rom, size, "56K Message Rev.") : card == &Megahertz::SPORTSTER_56K ? says(rom, size, "56K FAX EXT Rev.") : says(rom, size, "Sportster Voice 56000") || says(rom, size, "56K Voice EXT")) return card;
        }
        if (size < 6 || std::memcmp(rom, "\x89\x8b\x00\xbc\x2a\xae", 6)) return nullptr;
        for (const auto *card : {&Megahertz::XJ5560, &Megahertz::XJ1560})
            if (size > card->flash.size - 0x8000 && size <= card->flash.size) return card;
        return nullptr;
    }

    MegahertzBoard(const Megahertz::Card &card, const uint8_t *rom, size_t size, const uint8_t *dsp_rom, const uint8_t *settings)
        : card_(card, whole(card, rom, size, settings), words(card, dsp_rom)) {
        if (!card.external || card.si3034) return;
        // A new Courier's settings, of the same size, would be nonsense to it.
        uint8_t *chip = card_.eeprom.data.data();
        if (settings && std::memcmp(settings, FACTORY_SETTINGS, COURIER_SETTINGS_SIZE)) std::memcpy(chip, settings, COURIER_SETTINGS_SIZE);
        else {
            card_.eeprom.data.fill(0xff);
            if (card.messages) {
                chip[0] = 0x02;
                chip[1] = 0x00;
                for (size_t i : {0, 1}) std::memcpy(chip + 2 + i * sizeof MESSAGE_PROFILE, MESSAGE_PROFILE, sizeof MESSAGE_PROFILE);
                std::memcpy(chip + 0xfc, MESSAGE_SUM, sizeof MESSAGE_SUM);
            }
            if (card.flash.size != Megahertz::SPORTSTER.flash.size) return; // laid out otherwise, and blank they take &F0
            std::memcpy(chip, SPORTSTER_SETTINGS, sizeof SPORTSTER_SETTINGS);
            std::memcpy(chip + 0xfc, SPORTSTER_SUM, sizeof SPORTSTER_SUM);
        }
    }
    // Switches 1 to 8. A Sportster has no switch for the two that are left out.
    void set_switches(unsigned closed) override {
        static constexpr unsigned order[] = {COURIER_SWITCH_DTR_OVERRIDE, COURIER_SWITCH_NUMERIC, COURIER_SWITCH_RESULT_CODES, COURIER_SWITCH_NO_ECHO,
                                             COURIER_SWITCH_NO_AUTO_ANSWER, COURIER_SWITCH_CARRIER_OVERRIDE, COURIER_SWITCH_FACTORY, COURIER_SWITCH_COMMANDS};
        card_.switches = 0;
        for (unsigned i = 0; i < 8; ++i) if (closed & order[i]) card_.switches |= uint8_t(1u << i);
    }

    void reset() override {
        stopped_ = false;
        card_.reset();
        card_.to_host.clear();
        card_.local = {};
        now_ = 0;
        part_ = 0;
        ready_ = false;
    }
    void run_for(uint32_t us) override {
        part_ += uint64_t(us) * (card_.card.clock_hz / 10000);
        now_ += part_ / 100;
        part_ %= 100;
        if (stopped_) return;
        // The UART is the card's, and its firmware sets it up when it starts: a PC
        // that opens the port does so after that.
        if (!ready_ && now_ > card_.card.clock_hz / 2) {
            ready_ = true;
            card_.set_line(baud_, format_);
            lines();
        }
        try {
            card_.advance(now_);
        } catch (const std::exception &) {
            stopped_ = true; // an opcode that does not exist
        }
    }
    void format(uint32_t baud, int data, char parity, int stop) override {
        baud_ = baud;
        format_ = uint8_t((data - 5) | (stop == 2 ? 4 : 0) | (parity == 'O' ? 0x08 : parity == 'E' ? 0x18 : 0));
        if (ready_) card_.set_line(baud_, format_);
    }
    void set_signals(unsigned signals) override {
        signals_ = signals;
        if (ready_) lines();
    }
    void ring(bool on) override { card_.ringing = on; }
    void buttons(unsigned pressed) override { card_.press(pressed); }
    bool cable(int kind) override {
        // As the firmware knows them (0:cbe9-cc6b). There are more for Nokia and Ericsson.
        static constexpr uint32_t ids[] = {0, 0x200000, 0x1e0000, 0x210000, 0x0c0a0d};
        if (kind == COURIER_CABLE_NONE) { card_.unplug_cable(); return true; }
        // The XJ1560's firmware does not look for one, and the Sportster has no socket.
        if (kind < 0 || kind > COURIER_CABLE_TEST || &card_.card != &Megahertz::XJ5560) return false;
        card_.plug_cable(ids[kind]);
        return true;
    }
    bool off_hook() const override { return card_.off_hook(); }
    unsigned lamps() const override {
        return (card_.off_hook() ? COURIER_LAMP_OH : 0) | (card_.clear_to_send() ? COURIER_LAMP_CS : 0) | (card_.carrier() ? COURIER_LAMP_CD : 0) |
               (card_.auto_answer() ? COURIER_LAMP_AA : 0) | (card_.arq() ? COURIER_LAMP_ARQ : 0) | (card_.message_lamp() ? COURIER_LAMP_MESSAGE : 0);
    }
    unsigned status() const override {
        return (card_.clear_to_send() ? COURIER_CTS : 0) | (card_.data_set_ready() ? COURIER_DSR : 0) | (card_.carrier() ? COURIER_DCD : 0);
    }
    const uint8_t *settings() const override { return card_.card.external && !card_.card.si3034 ? card_.eeprom.data.data() : card_.flash.data() + card_.card.settings; }
    const uint8_t *rom(uint64_t &changes) const override {
        changes = card_.firmware_changes;
        return card_.flash.data();
    }
    uint8_t *messages(uint64_t &changes) override {
        changes = card_.message_changes();
        return card_.card.messages ? card_.messages.data() : nullptr;
    }
    uint8_t peek(uint32_t) const override { return 0xff; }
    void stats(courier_stats_t &s) const override {
        s.cycles = card_.core().cycle_count();
        s.dsp_pc = card_.core().program_counter();
        s.codec_rate = uint32_t(card_.sample_rate() + 0.5);
        s.dsp_instructions = card_.core().instruction_count();
        s.dsp_faults = stopped_;
    }
    std::deque<uint8_t> &sending() override { return card_.from_host; }
    std::deque<uint8_t> &received() override { return card_.to_host; }
    Telephone *telephone() override { return &card_; }
    Telephone *local() override { return card_.card.voice ? &card_.local : nullptr; }

private:
    static constexpr size_t UPDATE = 0x4004;
    Megahertz card_;
    uint64_t now_ = 0, part_ = 0;
    uint32_t baud_ = 2400;
    uint8_t format_ = 3;
    unsigned signals_ = 0;
    bool ready_ = false, stopped_ = false;

    // Two characters to a word, the first one high.
    static bool says(const uint8_t *rom, size_t size, const char *name) {
        const size_t length = std::strlen(name);
        for (size_t at = 0, same = 0; at + length <= (size & ~size_t(1)); ++at, same = 0) {
            while (same < length && rom[(at + same) ^ 1] == uint8_t(name[same])) ++same;
            if (same == length) return true;
        }
        return false;
    }
    void lines() { card_.set_lines(signals_ & COURIER_DTR, signals_ & COURIER_RTS); }
    static std::vector<uint8_t> whole(const Megahertz::Card &card, const uint8_t *rom, size_t size, const uint8_t *settings) {
        std::vector<uint8_t> flash(rom, rom + size);
        if (card.external) {
            if (size != card.flash.size) flash.insert(flash.begin(), UPDATE, 0xff);
            flash.resize(card.flash.size, 0xff);
            if (settings && card.si3034) std::memcpy(flash.data() + card.settings, settings, COURIER_MEGAHERTZ_SETTINGS_SIZE);
            return flash;
        }
        flash.resize(card.flash.size, 0xff);
        if (settings) std::memcpy(flash.data() + card.settings, settings, COURIER_MEGAHERTZ_SETTINGS_SIZE);
        return flash;
    }
    static std::vector<uint16_t> words(const Megahertz::Card &card, const uint8_t *rom) {
        std::vector<uint16_t> w(rom ? card.rom_words : 0);
        for (size_t i = 0; i < w.size(); ++i) w[i] = uint16_t(rom[i * 2] | rom[i * 2 + 1] << 8);
        return w;
    }
};

} // namespace courier_board
