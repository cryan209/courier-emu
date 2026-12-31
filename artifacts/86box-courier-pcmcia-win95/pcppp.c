/* Win95 DUN: stock Courier PC Card modem, local PPP and checked HTTP bodies. */
#define WINVER 0x0400
#define _WIN32_WINNT 0x0400
#include <windows.h>
#include <winsock.h>
#include <ras.h>
#include <stddef.h>

#define NAME "Courier PC Card Lab"
#define NUMBER "5551234"
#define DOWN 32768
#define UP 16384
#define CALLS 2
static RASENTRYA entry;
static RASDIALPARAMSA dial_params;
static HRASCONN link;
static WSADATA ws;
static char report[1024], rx[2048];
static DWORD bytes, began, elapsed[CALLS], entry_size;
static unsigned cycle;
static DWORD (WINAPI *dial)(void *, LPCSTR, LPRASDIALPARAMSA, DWORD, void *, LPHRASCONN);
static DWORD (WINAPI *hangup)(HRASCONN);
static DWORD (WINAPI *status)(HRASCONN, void *);

static DWORD close_ras(void) {
    DWORD state[40], started = GetTickCount(), rc;
    if (!link) return 0;
    rc = hangup(link);
    if (rc) return rc;
    do {
        Sleep(250);
        state[0] = sizeof(state);
        rc = status(link, state);
        if (rc == ERROR_INVALID_HANDLE || (!rc && state[1] == RASCS_Disconnected)) {
            link = 0;
            return 0;
        }
    } while (GetTickCount() - started < 10000);
    return rc ? rc : WAIT_TIMEOUT;
}

static void finish(const char *stage, DWORD code) {
    DWORD ended = close_ras();
    if (ended && !code) { stage = "RAS hangup"; code = ended; }
    if (code)
        wsprintfA(report, "Call %u: %s failed (%lu)\r\nRAS entry size: %lu\r\nDownload bytes checked: %lu", cycle + 1, stage, code, entry_size, bytes);
    else
        wsprintfA(report, "PASS: Windows 95 Dial-Up Networking\r\nCourier V.Everything PCMCIA\r\nTwo calls: %u bytes up, %u bytes down each\r\nHTTP exchange: %lu ms and %lu ms\r\nExact payloads, clean EOF and RAS hangup", UP, DOWN, elapsed[0], elapsed[1]);
    MessageBoxA(0, report, "Win95 Courier PC Card PPP", MB_OK | (code ? MB_ICONERROR : MB_ICONINFORMATION));
    ExitProcess(code ? 1 : 0);
}

static void prepare_ras(void) {
    typedef DWORD (WINAPI *set_t)(LPCSTR,LPCSTR,LPRASENTRYA,DWORD,LPBYTE,DWORD);
    HMODULE ras = LoadLibraryA("RASAPI32.DLL");
    set_t set;
    DWORD rc;
    static const DWORD versions[] = {offsetof(RASENTRYA, dwSubEntries), offsetof(RASENTRYA, dwType), sizeof(RASENTRYA)};
    if (!ras) finish("Load RASAPI32", GetLastError());
    set = (set_t)GetProcAddress(ras, "RasSetEntryPropertiesA");
    dial = (void *)GetProcAddress(ras, "RasDialA");
    hangup = (void *)GetProcAddress(ras, "RasHangUpA");
    status = (void *)GetProcAddress(ras, "RasGetConnectStatusA");
    if (!set || !dial || !hangup || !status) finish("Load RAS APIs", ERROR_PROC_NOT_FOUND);
    entry.dwfOptions = RASEO_RemoteDefaultGateway;
    entry.dwfNetProtocols = RASNP_Ip;
    entry.dwFramingProtocol = RASFP_Ppp;
    lstrcpyA(entry.szDeviceType, RASDT_Modem);
    lstrcpyA(entry.szDeviceName, "Courier V.Everything PCMCIA");
    lstrcpyA(entry.szLocalPhoneNumber, NUMBER);
    for (unsigned i = 0; i < sizeof(versions)/sizeof(versions[0]); i++) {
        entry_size = entry.dwSize = versions[i];
        rc = set(0, NAME, &entry, entry.dwSize, 0, 0);
        if (!rc) break;
    }
    if (rc) finish("RasSetEntryPropertiesA", rc);
    dial_params.dwSize = offsetof(RASDIALPARAMSA, dwSubEntry);
    lstrcpyA(dial_params.szEntryName, NAME);
    lstrcpyA(dial_params.szUserName, "ppp");
    lstrcpyA(dial_params.szPassword, "ppp");
}

static void connect_ras(void) {
    DWORD rc = dial(0, 0, &dial_params, 0, 0, &link);
    if (rc == 632 && !link) {
        dial_params.dwSize = sizeof(dial_params);
        rc = dial(0, 0, &dial_params, 0, 0, &link);
    }
    if (rc) finish("RasDialA", rc);
}

static int readable(SOCKET socket) {
    fd_set f;
    struct timeval t = {30, 0};
    FD_ZERO(&f);
    FD_SET(socket, &f);
    return select(0, &f, 0, 0, &t) == 1;
}

static void send_all(SOCKET sock, const char *data, int size) {
    while (size > 0) {
        int sent = send(sock, data, size, 0);
        if (sent <= 0) finish("HTTP send", sent ? (DWORD)WSAGetLastError() : ERROR_HANDLE_EOF);
        data += sent;
        size -= sent;
    }
}

static void exchange(void) {
    char request[128];
    struct sockaddr_in addr = {0};
    unsigned marks = 0, headers = 0;
    char code[3];
    SOCKET sock;
    int n = WSAStartup(MAKEWORD(1,1), &ws);
    if (n) finish("Winsock", (DWORD)n);
    sock = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (sock == INVALID_SOCKET) finish("socket", (DWORD)WSAGetLastError());
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = inet_addr("10.0.2.2");
    addr.sin_port = htons(8080);
    if (connect(sock, (struct sockaddr *)&addr, sizeof(addr))) finish("TCP connect", (DWORD)WSAGetLastError());
    began = GetTickCount();
    n = wsprintfA(request, "POST /call%u HTTP/1.0\r\nHost: 10.0.2.2\r\nContent-Length: %u\r\n\r\n", cycle + 1, UP);
    send_all(sock, request, n);
    for (unsigned off = 0; off < UP; off += sizeof(rx)) {
        for (unsigned i = 0; i < sizeof(rx); i++) {
            unsigned at = off + i;
            rx[i] = (char)((at*17) ^ (at>>4) ^ ((cycle+1)*71));
        }
        send_all(sock, rx, sizeof(rx));
    }
    do {
        if (!readable(sock)) finish("HTTP receive timeout", WAIT_TIMEOUT);
        n = recv(sock, rx, sizeof(rx), 0);
        if (n < 0) finish("HTTP receive", (DWORD)WSAGetLastError());
        for (int i = 0; i < n; i++) {
            unsigned char c = (unsigned char)rx[i];
            if (marks == 4) {
                if (bytes >= DOWN || c != (unsigned char)((bytes*29) ^ (bytes>>3) ^ (bytes>>10) ^ ((cycle+1)*43)))
                    finish("HTTP body mismatch", ERROR_INVALID_DATA);
                bytes++;
            } else {
                if (headers >= 9 && headers <= 11) code[headers-9] = c;
                if (++headers > 4096) finish("HTTP headers too long", ERROR_INVALID_DATA);
                if (c == "\r\n\r\n"[marks]) marks++;
                else marks = c == '\r' ? 1 : 0;
                if (marks == 4 && (headers < 12 || code[0]!='2' || code[1]!='0' || code[2]!='0'))
                    finish("HTTP status", ERROR_INVALID_DATA);
            }
        }
    } while (n);
    if (bytes != DOWN) finish("Short HTTP body", ERROR_HANDLE_EOF);
    elapsed[cycle] = GetTickCount() - began;
    closesocket(sock);
    WSACleanup();
}

void start(void) {
    prepare_ras();
    for (cycle = 0; cycle < CALLS; cycle++) {
        DWORD rc;
        bytes = 0;
        connect_ras();
        exchange();
        rc = close_ras();
        if (rc) finish("RAS hangup", rc);
        if (cycle + 1 < CALLS) Sleep(5000);
    }
    finish("PASS", 0);
}
