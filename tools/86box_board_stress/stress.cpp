/* Runs 86Box's Courier boards (char_courier_board.cpp and what is under it) without
   86Box, for the sanitizers: two modems call each other while the machine is even, slow
   or paused, and are closed at any moment. See run.sh. */
#include <chrono>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <functional>
#include <string>
#include <thread>
#include <arpa/inet.h>
#include <atomic>
#include <random>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>
#include <vector>
#include <86box/86box.h>
#include <86box/char_courier.h>
#include <86box/char_courier_board.h>
#include <86box/modem/modem_softmodem.h>
#include "../char/courier/courieremulib.h"

using Clock = std::chrono::steady_clock;
static std::string roms, nvrs;

extern "C" {
void pclog(const char *fmt, ...) { va_list ap; va_start(ap, fmt); std::printf("    log: "); std::vprintf(fmt, ap); va_end(ap); }
FILE *rom_fopen(const char *fn, char *mode) { return std::fopen((roms + "/" + fn).c_str(), mode); }
char *nvr_path(char *str) { static char path[1024]; std::snprintf(path, sizeof(path), "%s/%s", nvrs.c_str(), str); return path; }
FILE *nvr_fopen(char *str, char *mode) { return std::fopen(nvr_path(str), mode); }
FILE *plat_fopen(const char *path, const char *mode) { return std::fopen(path, mode); }
void  plat_delay_ms(uint32_t ms) { std::this_thread::sleep_for(std::chrono::milliseconds(ms)); }
uint32_t plat_get_ticks(void) { return uint32_t(std::chrono::duration_cast<std::chrono::milliseconds>(Clock::now().time_since_epoch()).count()); }
modem_softmodem_t *softmodem_init(softmodem_gpi_cb_t, void *) { return nullptr; }
void softmodem_close(modem_softmodem_t *) {}
void softmodem_sample(modem_softmodem_t *, int16_t, int16_t *out) { *out = 0; }
void softmodem_set_gpo(modem_softmodem_t *, uint16_t) {}
void softmodem_call(modem_softmodem_t *, const char *, bool, uint32_t) {}
bool softmodem_online(const modem_softmodem_t *) { return false; }
void softmodem_hold(modem_softmodem_t *, bool) {}
int  softmodem_data_read(modem_softmodem_t *, uint8_t *, int) { return 0; }
int  softmodem_data_write(modem_softmodem_t *, const uint8_t *, int) { return 0; }
}

struct Modem {
    courier_board_t *board = nullptr;
    std::string      text;
    unsigned         status = 0;
    void open(int port, const courier_line_t &line, const char *firmware)
    {
        char name[32];
        std::snprintf(name, sizeof(name), "stress%d.nvr", port);
        const std::string path = std::string("roms/modem/courier/") + firmware;
        const unsigned switches = COURIER_SWITCHES_DEFAULT | COURIER_SWITCH_DTR_OVERRIDE;
#ifdef COURIER_ROM_DSP_V92
        board = courier_board_open(path.c_str(), COURIER_ROM_DSP, name, 0, switches, &line);
#elif defined(COURIER_CONFIG_CABLE)
        board = courier_board_open(path.c_str(), name, 0, switches, 0, &line);
#else
        board = courier_board_open(path.c_str(), name, 0, switches, &line);
#endif
        if (!board) { std::printf("no ROMs\n"); std::exit(2); }
        const uint8_t start[] = { 9, 3, 2, 8, 3, 0, 4, 1, 5, 0x80, 6, 0x25, 7, 0, 8, 0, 1, 3 };
        courier_board_send(board, start, sizeof(start));
    }
    void say(const std::string &what)
    {
        for (const char c : what) { const uint8_t r[2] = { 0, uint8_t(c) }; courier_board_send(board, r, 2); }
    }
    void tick()
    {
        uint8_t data[8192];
        courier_board_tick(board);
#if defined(COURIER_ROM_DSP_V92) || defined(COURIER_CONFIG_CABLE)
        const size_t len = courier_board_receive(board, data, sizeof(data), 0);
#else
        const size_t len = courier_board_receive(board, data, sizeof(data));
#endif
        for (size_t i = 0; i < len; i += 2) {
            if (data[i] == 0) text += char(data[i + 1]);
            if (data[i] == 1) {
                if (std::getenv("VERBOSE") && (status != data[i + 1])) std::printf("    %p lines %02x\n", (void *) this, data[i + 1]);
                status = data[i + 1];
            }
        }
    }
    void close() { const auto t = Clock::now(); courier_board_close(board); board = nullptr;
        const auto ms = std::chrono::duration_cast<std::chrono::milliseconds>(Clock::now() - t).count();
        if (ms > 1500) { std::printf("  FAIL: closing took %lld ms\n", (long long) ms); _exit(1); } }
};

static std::atomic<bool> enough { false };
static std::atomic<unsigned> links { 0 }, messages { 0 }, sounds { 0 }, heard_back { 0 };

static sockaddr_in local(int port)
{
    sockaddr_in to {};
    to.sin_family = AF_INET; to.sin_port = htons(uint16_t(port)); to.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    return to;
}

/* Another computer that calls, and says nonsense. */
static void bad_caller(unsigned seed)
{
    std::mt19937 rnd(seed);
    while (!enough) {
        for (int port = 3370; (port < 3378) && !enough; port++) {
            const int s = socket(AF_INET, SOCK_STREAM, 0), yes = 1;
            const sockaddr_in to = local(port);
            timeval wait { 0, 100000 };
            setsockopt(s, SOL_SOCKET, SO_NOSIGPIPE, &yes, sizeof(yes));
            setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, &wait, sizeof(wait));
            if (connect(s, reinterpret_cast<const sockaddr *>(&to), sizeof(to)) == 0) {
                links++;
                std::string data;
                if (rnd() % 8) data = std::string("H\x07\0CL1", 6) + char(rnd() & 1) + "200";
                for (int n = int(rnd() % 40); n > 0; n--) {
                    static const char kinds[] = "HRBNASYFD?";
                    const size_t len = (rnd() % 4) ? rnd() % 40 : rnd() % 9000;
                    data += kinds[rnd() % 10]; data += char(len); data += char(len >> 8);
                    for (size_t i = (rnd() % 10) ? len : len / 2; i > 0; i--) data += char(rnd());
                }
                send(s, data.data(), data.size(), 0);
                std::this_thread::sleep_for(std::chrono::milliseconds(rnd() % 300));
            }
            close(s);
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
    }
}

/* A SIP server that is out of its mind: calls, and answers with what it got, changed. */
static void bad_server(int port, int to_port, unsigned seed)
{
    std::mt19937 rnd(seed);
    const int s = socket(AF_INET, SOCK_DGRAM, 0);
    const sockaddr_in me = local(port), to = local(to_port);
    timeval wait { 0, 3000 };
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &wait, sizeof(wait));
    if (bind(s, reinterpret_cast<const sockaddr *>(&me), sizeof(me)) != 0) { std::printf("  FAIL: no port\n"); _exit(1); }
    std::string last;
    int media = 0;
    const auto tell = [&](std::string m) {
        if (rnd() % 3 == 0)
            for (int n = 1 + int(rnd() % 6); (n > 0) && !m.empty(); n--) {
                const size_t at = rnd() % m.size();
                switch (rnd() % 5) {
                    case 0: m[at] = char(rnd()); break;
                    case 1: m.erase(at, 1 + rnd() % 30); break;
                    case 2: m.insert(at, std::string(rnd() % 3000, char(rnd()))); break;
                    case 3: m.insert(at, m.substr(rnd() % m.size(), rnd() % 200)); break;
                    default: m.insert(at, std::to_string(uint64_t(rnd()) * rnd())); break;
                }
            }
        sendto(s, m.data(), std::min<size_t>(m.size(), 9000), 0, reinterpret_cast<const sockaddr *>(&to), sizeof(to));
        messages++;
    };
    const std::string sdp = "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=x\r\nc=IN IP4 127.0.0.1\r\nt=0 0\r\nm=audio 40000 RTP/AVP 0 8\r\n";
    for (unsigned turn = 0; !enough; turn++) {
        char buffer[65536];
        const ssize_t got = recv(s, buffer, sizeof(buffer), 0);
        if (got > 0) {
            last.assign(buffer, size_t(got));
            heard_back++;
            const size_t m = last.find("m=audio ");
            if (m != std::string::npos) media = std::atoi(last.c_str() + m + 8);
        }
        if ((got > 0) && last.compare(0, 4, "SIP/")) {
            static const char *const lines[] = { "100 Trying", "180 Ringing", "183 Progress", "200 OK", "200 OK", "200 OK", "401 Unauthorized",
                "407 Proxy", "423 Brief", "486 Busy", "500 Bad", "999999999999 X", "-1 Y" };
            std::string head = last.substr(last.find('\n') + 1);
            head = head.substr(0, head.find("Content-"));
            tell(std::string("SIP/2.0 ") + lines[rnd() % 13] + "\r\n" + head + ((rnd() % 2) ? "WWW-Authenticate: Digest realm=\"x\", nonce=\"y\", qop=\"auth\"\r\n" : "Min-Expires: 9999999999\r\n") +
                 "Content-Length: " + std::to_string(sdp.size()) + "\r\n\r\n" + sdp);
        }
        if (turn % 40 == 0) {
            static const char *const methods[] = { "INVITE", "INVITE", "INVITE", "BYE", "CANCEL", "ACK", "OPTIONS", "NOTIFY", "NONSENSE" };
            static unsigned call = 0;
            const char *method = methods[rnd() % 9];
            call += (rnd() % 4 == 0);
            tell(std::string(method) + " sip:a@127.0.0.1 SIP/2.0\r\nVia: SIP/2.0/UDP 127.0.0.1;branch=z9hG4bK" + std::to_string(rnd() % 50) + "\r\nFrom: <sip:f@127.0.0.1>;tag=f\r\nTo: <sip:a@127.0.0.1>\r\nCall-ID: c" +
                 std::to_string(call) + "\r\nContact: <sip:f@127.0.0.1>\r\nCSeq: " + std::to_string(rnd() % 9) + " " + method + "\r\nContent-Length: " + std::to_string(sdp.size()) + "\r\n\r\n" + sdp);
        }
        if (media > 0) {
            static uint32_t stamp = 0;
            uint8_t p[2000];
            const size_t len = (rnd() % 5) ? 172 : rnd() % sizeof(p);
            for (uint8_t &b : p) b = uint8_t(rnd());
            stamp = (rnd() % 20) ? stamp + 160 : rnd();
            p[0] = (rnd() % 5) ? 0x80 : p[0]; p[1] = (rnd() % 5) ? 0 : p[1];
            p[4] = uint8_t(stamp >> 24); p[5] = uint8_t(stamp >> 16); p[6] = uint8_t(stamp >> 8); p[7] = uint8_t(stamp);
            if (rnd() % 5) p[8] = p[9] = p[10] = p[11] = 1;
            const sockaddr_in there = local(media);
            sendto(s, p, len, 0, reinterpret_cast<const sockaddr *>(&there), sizeof(there));
            sounds++;
        }
    }
    close(s);
}

/* Up to limit s of the machine's time; pace says how it runs. */
static bool until(Modem &a, Modem &b, int limit, const std::function<bool()> &done, const std::function<void(int)> &pace = {})
{
    for (int ms = 0; ms < limit * 1000; ms++) {
        if (pace) pace(ms);
        a.tick(); b.tick();
        if (done()) return true;
    }
    return false;
}

int main(int argc, char **argv)
{
    if (argc < 4) return 2;
    setvbuf(stdout, nullptr, _IONBF, 0);
    roms = argv[1]; nvrs = argv[2];
    const std::string how = argv[3];
    const auto end = Clock::now() + std::chrono::seconds(argc > 4 ? std::atoi(argv[4]) : 50);
    const int port = argc > 5 ? std::atoi(argv[5]) : 15061;
    const std::string pa = "127.0.0.1:" + std::to_string(port), pb = "127.0.0.1:" + std::to_string(port + 1);
    std::srand(1);
    const auto has = [](const Modem &m, const char *t) { return m.text.find(t) != std::string::npos; };
    int calls = 0, connected = 0;
    if (how == "noise") {
        Modem a, b;
        courier_line_t la {}, lb {};
        la.number = "100"; lb.number = "200";
#ifdef COURIER_ROM_DSP_V92
        lb.russian = 1;
#endif
        lb.others = COURIER_OTHERS_NETWORK; lb.hosts = ""; lb.direct = 1;
        la.sip_server = pb.c_str(); la.sip_user = "a"; la.sip_password = "p"; la.sip_port = port;
        std::thread one(bad_caller, 1), two(bad_caller, 2), three(bad_server, port + 1, port, 3);
        a.open(1, la, "courier403.bin"); b.open(2, lb, "courier403.bin");
        until(a, b, 4, [] { return false; });
        for (int n = 0; Clock::now() < end; n++) {
            /* They answer, call, and hang up. */
            a.say((n % 3) ? "ATDT300\r" : "ATA\r"); b.say("ATA\r");
            until(a, b, 15, [&] { return Clock::now() > end; }, [](int) { std::this_thread::sleep_for(std::chrono::microseconds(300)); });
            a.say("\r"); b.say("\r");
            until(a, b, 2, [] { return false; });
            a.say("ATH\r"); b.say("ATH\r");
            until(a, b, 2, [] { return false; });
        }
        a.close(); b.close();
        enough = true;
        one.join(); two.join(); three.join();
        std::printf("PASS noise: %u links, %u messages, %u sounds sent; %u messages from the modem\n", links.load(), messages.load(), sounds.load(), heard_back.load());
        return 0;
    }
    do {
        Modem a, b;
        courier_line_t la {}, lb {};
        la.number = "100"; lb.number = "200";
#ifdef COURIER_ROM_DSP_V92
        lb.russian = 1;
#endif
        std::string number = "200";
        if (how == "sip") {
            la.sip_server = pb.c_str(); la.sip_user = ""; la.sip_password = ""; la.sip_port = port;
            lb.sip_server = pa.c_str(); lb.sip_user = ""; lb.sip_password = ""; lb.sip_port = port + 1;
            number = "300";
        } else if (how == "hosts") {
            la.others = lb.others = COURIER_OTHERS_NETWORK;
            la.hosts = lb.hosts = "no-such-host.invalid, 127.0.0.1 nor-this.invalid";
            number = (calls & 1) ? "300" : "200";
        } else if (how == "direct" || how == "escape")
            la.direct = lb.direct = 1;
        a.open(1, la, "courier403.bin"); b.open(2, lb, how == "escape" ? "courier403.bin" : "courier7314_25.bin");
        const auto fast = [&](int ms) { /* with trouble, and at most twice as fast as it is if others have their own time */
            if (std::rand() % 4000 == 0) std::this_thread::sleep_for(std::chrono::milliseconds(std::rand() % 1200));
            if ((how == "sip") || (how == "hosts")) std::this_thread::sleep_for(std::chrono::microseconds(500)); };
        until(a, b, 4, [] { return false; });
        a.say("ATE0S7=60\r"); b.say("ATE0S0=0\r");
        if (!until(a, b, 6, [&] { return has(a, "OK") && has(b, "OK"); })) { std::printf("  FAIL: no OK\n"); _exit(1); }
        until(a, b, 1, [] { return false; }); /* it takes nothing before the end of the line */
        a.text.clear(); b.text.clear();
        a.say("ATDT" + number + "\r");
        const bool nobody = (how == "hosts") && (number == "300");
        if (nobody) {
            const bool busy = until(a, b, 40, [&] { return has(a, "BUSY"); }, fast);
            std::printf("  call %d: nobody has the number: %s\n", calls, busy ? "BUSY" : "FAIL");
            if (!busy) _exit(1);
        } else {
            if (!until(a, b, 40, [&] { return has(b, "RING"); }, fast)) { std::printf("  FAIL: no RING; caller \"%s\"\n", a.text.c_str()); _exit(1); }
            until(a, b, 1, [] { return false; }, fast);
            if (calls % 3 != 2) b.say("ATA\r");
            /* The rest is cut off at any moment, but some calls get to connect. */
            const int most = (calls == 0) ? 60 : std::rand() % 20;
            const bool up = until(a, b, most, [&] { return (has(a, "CONNECT") && has(b, "CONNECT")) || (Clock::now() > end); }, fast);
            connected += up && has(a, "CONNECT");
            if (how == "escape") {
                if (!up || !has(a, "CONNECT") || !has(b, "CONNECT")) return 3;
                auto advance = [&](int seconds) { until(a, b, seconds, [] { return false; }); };
                advance(5);
                a.text.clear();
                b.text.clear();
                for (const char *literal : { "++x", "++++", "++" }) {
                    a.say(literal);
                    advance(2);
                }
                if (b.text != "++x++++++") {
                    std::printf("FAIL: changed literal plus signs (%zu bytes)\n", b.text.size());
                    return 4;
                }
                b.text.clear();
                a.say("+++");
                advance(5);
                /* The 403 firmware forwards the guarded sequence once. */
                const bool ok = has(a, "OK") && b.text == "+++";
                std::printf("%s: guarded escape, peer received %zu bytes\n", ok ? "PASS" : "FAIL", b.text.size());
                a.close();
                b.close();
                return ok ? 0 : 5;
            }
            if (up && has(a, "CONNECT")) { a.say(std::string(2000, 'x')); until(a, b, 5, [&] { return false; }, fast); }
            std::printf("  call %d: rang, %s\n", calls, up ? "connected" : "cut off");
        }
        calls++;
        if (calls & 1) { a.close(); b.close(); } else { b.close(); a.close(); }
    } while (Clock::now() < end);
    std::printf("PASS %s: %d calls, %d connected\n", how.c_str(), calls, connected);
    return 0;
}
