// Where the firmware keeps its profile in the settings. Every place
// here was found by giving the command, saving with AT&W and seeing what moved.
#include "courieremulib.h"

#include <cstdlib>
#include <cstring>

#include "factory_settings.hpp"

namespace {

struct Field { const char *name; uint8_t at, shift, mask, most; };
constexpr Field FIELDS[] = {
    {"F", 0x00, 0, 0x01, 1},   {"P", 0x00, 2, 0x01, 1},   {"X", 0x00, 4, 0x07, 7},   {"B", 0x02, 0, 0x01, 1},
    {"M", 0x02, 3, 0x03, 3},   {"L", 0x02, 6, 0x03, 3},   {"&G", 0x03, 0, 0x03, 2},  {"&B", 0x03, 3, 0x03, 2},
    {"&A", 0x03, 6, 0x03, 3},  {"&K", 0x04, 0, 0x03, 3},  {"&H", 0x04, 5, 0x03, 3},  {"&M", 0x05, 0, 0x07, 5},
    {"&I", 0x05, 4, 0x07, 5},  {"&R", 0x06, 0, 0x03, 2},  {"&Y", 0x07, 0, 0x03, 3},  {"&P", 0x08, 0, 0x01, 1},
    {"&L", 0x08, 2, 0x01, 1},  {"&S", 0x09, 0, 0x07, 5},  {"&U", 0x0c, 0, 0x3f, 39}, {"&N", 0x0d, 0, 0x3f, 39},
};

int register_at(int n) {
    if (n == 0) return 0x13;
    if (n >= 2 && n <= 15) return 0x12 + n;
    if (n == 19) return 0x22;
    if (n >= 21 && n <= 29) return 0x23 + n - 21;
    if (n >= 31 && n <= 44) return 0x2c + n - 31;
    if (n == 51) return 0x3a;
    if (n >= 53 && n <= 61) return 0x3b + n - 53;
    return n == 69 ? 0x44 : -1;
}

bool find(const char *name, Field &field) {
    for (const auto &f : FIELDS) if (!std::strcmp(f.name, name)) { field = f; return true; }
    if (name[0] != 'S' || name[1] < '0' || name[1] > '9') return false;
    const int at = register_at(std::atoi(name + 1));
    field = {name, uint8_t(at), 0, 0xff, 0xff};
    return at >= 0;
}

uint8_t sum(const uint8_t *s, size_t size) {
    unsigned total = 0;
    while (size) total += s[--size];
    return uint8_t(total);
}
uint16_t crc(const uint8_t *s, size_t size) {
    unsigned c = 0xffff;
    for (size_t i = 0; i < size; ++i) {
        c ^= s[i];
        for (int bit = 0; bit < 8; ++bit) c = c >> 1 ^ (c & 1 ? 0x8408 : 0);
    }
    return uint16_t(c);
}

// The V.92 model's settings are four records, of which the firmware writes a new
// one each time and erases the others when they are full. The last to be written
// has the highest number. Whether it is right is its CRC, over all before it.
constexpr size_t RECORD = 0x1000, SUM = 0xfa1, NUMBER = 0xffa, CRC = 0xffe;
uint32_t number(const uint8_t *r) { return r[NUMBER] | r[NUMBER + 1] << 8 | uint32_t(r[NUMBER + 2] | r[NUMBER + 3] << 8) << 16; }
void seal(uint8_t *r) {
    r[SUM] = sum(r, SUM);
    const uint16_t c = crc(r, CRC);
    r[CRC] = uint8_t(c);
    r[CRC + 1] = uint8_t(c >> 8);
}

// The profile of either model, from its first byte.
struct Profile {
    const uint8_t *at = nullptr, *record = nullptr;
    int phones = 0;
};
Profile profile(const uint8_t *s, size_t size) {
    if (size == COURIER_SETTINGS_SIZE) return {s, s, 0xfd};
    const uint8_t *best = nullptr;
    if (size == COURIER_V92_SETTINGS_SIZE)
        for (const uint8_t *r = s; r < s + size; r += RECORD)
            if (number(r) != 0xffffffff && crc(r, CRC) == (r[CRC] | r[CRC + 1] << 8) && (!best || number(r) > number(best))) best = r;
    return best ? Profile{best + 0x1d, best, 0x3d8 - 0x1d} : Profile{};
}
// The last byte of an EEPROM is the sum of all but itself and its neighbour.
void changed(uint8_t *s, size_t size, const Profile &p) {
    if (size == COURIER_SETTINGS_SIZE) s[511] = sum(s, 510);
    else seal(s + (p.record - s));
}

// Numbers are packed five bits to a character, and zero ends one.
constexpr char CHARACTERS[] = " 0123456789@,!#*?/PRTW()-;";
constexpr int PHONE = 24;

} // namespace

extern "C" {

size_t courier_settings_size(int model) { return model == COURIER_MODEL_V92 ? COURIER_V92_SETTINGS_SIZE : COURIER_SETTINGS_SIZE; }

void courier_settings_factory(uint8_t *s, size_t size) {
    using namespace courier_board;
    if (size == COURIER_SETTINGS_SIZE) std::memcpy(s, FACTORY_SETTINGS, size);
    if (size != COURIER_V92_SETTINGS_SIZE) return;
    std::memset(s, 0xff, size);
    std::memset(s, 0, SUM);
    // The features that the maker sold it with, as on the board that was read. A
    // clear bit in byte 0 says which of the four bytes after it are given; that
    // board has them all, but the country, byte 1, is left at the firmware's own.
    // Byte 2 has V.90; bit 2 of byte 4, among other things, remote access and ATY15.
    s[0] = 0xc2;
    s[2] = 0x1f;
    s[3] = 0x07;
    s[4] = 0x1e;
    std::memcpy(s + 0x1d, FACTORY_PROFILE_V92, sizeof FACTORY_PROFILE_V92);
    // What it also saves, of which E44h on are S71 to S73.
    for (const auto &x : FACTORY_REST_V92) s[x.at] = x.value;
    s[NUMBER] = 1;
    s[NUMBER + 1] = s[NUMBER + 2] = s[NUMBER + 3] = 0;
    seal(s);
}
int courier_settings_valid(const uint8_t *s, size_t size) {
    const Profile p = profile(s, size);
    return p.at && (size != COURIER_SETTINGS_SIZE || s[511] == sum(s, 510));
}

int courier_settings_get(const uint8_t *s, size_t size, const char *name) {
    const Profile p = profile(s, size);
    if (!p.at) return -1;
    if (!std::strcmp(name, "&T")) return p.at[0x08] & 0x20 ? 4 : 5;
    Field f;
    return find(name, f) ? p.at[f.at] >> f.shift & f.mask : -1;
}
int courier_settings_set(uint8_t *s, size_t size, const char *name, int value) {
    const Profile p = profile(s, size);
    if (!p.at) return -1;
    Field f{"&T", 0x08, 5, 0x01, 1};
    if (!std::strcmp(name, "&T")) {
        if (value != 4 && value != 5) return -1;
        value = value == 4;
    } else if (!find(name, f)) return -1;
    if (value < 0 || value > f.most) return -1;
    uint8_t &byte = s[p.at - s + f.at];
    byte = uint8_t((byte & ~(f.mask << f.shift)) | value << f.shift);
    changed(s, size, p);
    return 0;
}

void courier_settings_get_phone(const uint8_t *s, size_t size, int slot, char *number) {
    const Profile profiled = profile(s, size);
    int length = 0;
    for (int bit = 0; profiled.at && slot >= 0 && slot < COURIER_PHONES && length < COURIER_PHONE_LENGTH; bit += 5) {
        const uint8_t *p = profiled.at + profiled.phones + PHONE * slot + bit / 8;
        const unsigned code = (p[0] << 8 | p[1]) >> (11 - bit % 8) & 31;
        if (!code) break;
        number[length++] = code < sizeof CHARACTERS - 1 ? CHARACTERS[code] : '?';
    }
    number[length] = 0;
}
int courier_settings_set_phone(uint8_t *s, size_t size, int slot, const char *number) {
    const Profile p = profile(s, size);
    if (!p.at || slot < 0 || slot >= COURIER_PHONES || std::strlen(number) > COURIER_PHONE_LENGTH) return -1;
    uint8_t packed[PHONE]{};
    for (int bit = 0; *number; ++number, bit += 5) {
        const char *c = std::strchr(CHARACTERS + 1, *number);
        if (!c || *c == '?') return -1;
        const unsigned code = unsigned(c - CHARACTERS) << (11 - bit % 8);
        packed[bit / 8] |= uint8_t(code >> 8);
        packed[bit / 8 + 1] |= uint8_t(code);
    }
    std::memcpy(s + (p.at - s) + p.phones + PHONE * slot, packed, sizeof packed);
    changed(s, size, p);
    return 0;
}
}
