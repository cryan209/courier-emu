/* Win95 COM3 (Courier PC Card) <-> COM1 (Courier desktop) data call.
 * Build without a C runtime; see README.md. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

#ifndef HST
#define HST 0
#endif
#ifndef REVERSE
#define REVERSE 0
#endif

#define COUNT 2000
#define FORMAT "&F1V1Q0E0&C1&D2&H1&R2&I0"
#if HST
#define MODULATION "B1"
#define CARRIER "16800/ARQ/HST/HST/V42BIS"
#else
#define MODULATION "B0"
#define CARRIER "33600/ARQ/V34/LAPM/V42BIS"
#endif

struct port {
    const char *name, *number;
    HANDLE handle;
    unsigned got;
};
static struct port ports[] = {
    {"COM3", "5550103", INVALID_HANDLE_VALUE, 0},
    {"COM1", "5550101", INVALID_HANDLE_VALUE, 0},
};
static BYTE sent[2][COUNT], received[2][COUNT];
static char report[1536], text[384];

static void finish(const char *message, const struct port *port, DWORD error) {
    for (unsigned i = 0; i < 2; i++) {
        if (ports[i].handle == INVALID_HANDLE_VALUE) continue;
        EscapeCommFunction(ports[i].handle, CLRDTR);
        CloseHandle(ports[i].handle);
    }
    if (port)
        wsprintfA(report, "%s (%s, status %lu).\r\nLast response: %s", message, port->name, error, text);
    else
        wsprintfA(report, "%s\r\n%s -> %s\r\nCONNECT " CARRIER
                  "\r\n%u exact bytes in each direction", message,
                  ports[REVERSE].name, ports[!REVERSE].name, COUNT);
    MessageBoxA(0, report, "Win95 Courier call", MB_OK | (port ? MB_ICONERROR : MB_ICONINFORMATION));
    ExitProcess(port ? 1 : 0);
}

static void open_port(struct port *port) {
    DCB d = {sizeof(d)};
    COMMTIMEOUTS times = {MAXDWORD, 0, 0, 0, 8000};
    HANDLE h = port->handle = CreateFileA(port->name, GENERIC_READ | GENERIC_WRITE, 0, 0, OPEN_EXISTING, 0, 0);
    if (h == INVALID_HANDLE_VALUE || !SetupComm(h, 4096, 4096) || !GetCommState(h, &d))
        finish("Cannot open port", port, GetLastError());
    d.BaudRate = CBR_115200;
    d.ByteSize = 8;
    d.Parity = NOPARITY;
    d.StopBits = ONESTOPBIT;
    d.fBinary = d.fOutxCtsFlow = TRUE;
    d.fParity = d.fOutxDsrFlow = d.fDsrSensitivity = d.fInX = d.fOutX = d.fAbortOnError = FALSE;
    d.fDtrControl = DTR_CONTROL_ENABLE;
    d.fRtsControl = RTS_CONTROL_ENABLE;
    if (!SetCommState(h, &d) || !SetCommTimeouts(h, &times) || !PurgeComm(h, PURGE_RXCLEAR | PURGE_TXCLEAR))
        finish("Cannot configure port", port, GetLastError());
}

static void send_bytes(struct port *port, const void *bytes, DWORD count) {
    DWORD written = 0;
    if (!WriteFile(port->handle, bytes, count, &written, 0))
        finish("Write failed", port, GetLastError());
    if (written != count) finish("Short write", port, written);
}

static void send_text(struct port *port, const char *s) {
    send_bytes(port, s, lstrlenA(s));
}

static int contains(const char *s, const char *word) {
    for (; *s; s++) {
        unsigned n = 0;
        while (word[n] && word[n] == s[n]) n++;
        if (!word[n]) return 1;
    }
    return 0;
}

static void expect(struct port *port, const char *line, DWORD timeout) {
    DWORD start = GetTickCount();
    unsigned used = 0;
    text[0] = 0;
    do {
        DWORD count;
        if (!ReadFile(port->handle, text + used, sizeof(text) - 1 - used, &count, 0))
            finish("Read failed", port, GetLastError());
        used += count;
        text[used] = 0;
        if (contains(text, line)) return;
        if (used == sizeof(text) - 1) break;
        Sleep(20);
    } while (GetTickCount() - start < timeout);
    finish(line, port, WAIT_TIMEOUT);
}

void start(void) {
    char dial[48];
    DWORD began;
    struct port *caller = &ports[REVERSE], *answerer = &ports[!REVERSE];
    open_port(caller);
    open_port(answerer);
    Sleep(300);
    send_text(answerer, "AT" FORMAT MODULATION "S0=1\r");
    expect(answerer, "\r\nOK\r\n", 5000);
    send_text(caller, "AT" FORMAT MODULATION "S0=0\r");
    expect(caller, "\r\nOK\r\n", 5000);
    wsprintfA(dial, "ATDT%s\r", answerer->number);
    send_text(caller, dial);
    expect(caller, "CONNECT " CARRIER "\r\n", 50000);
    expect(answerer, "CONNECT " CARRIER "\r\n", 12000);
    Sleep(2000);
    for (unsigned p = 0; p < 2; p++) {
        DWORD errors;
        if (!ClearCommError(ports[p].handle, &errors, 0))
            finish("Cannot read UART status", &ports[p], GetLastError());
        for (unsigned n = 0; n < COUNT; n++) sent[p][n] = (BYTE) ((n + (n >> 8)) ^ (p ? 255 : 0));
        send_bytes(&ports[p], sent[p], COUNT);
    }
    began = GetTickCount();
    while (GetTickCount() - began < 20000 && (ports[0].got < COUNT || ports[1].got < COUNT)) {
        for (unsigned p = 0; p < 2; p++) {
            struct port *dest = &ports[p];
            DWORD count, errors;
            if (dest->got == COUNT) continue;
            if (!ReadFile(dest->handle, received[p] + dest->got, COUNT - dest->got, &count, 0) ||
                !ClearCommError(dest->handle, &errors, 0))
                finish("Read failed", dest, GetLastError());
            if (errors) finish("UART error", dest, errors);
            dest->got += count;
        }
        Sleep(10);
    }
    for (unsigned p = 0; p < 2; p++) {
        if (ports[p].got != COUNT) finish("Short payload (bytes received)", &ports[p], ports[p].got);
        for (unsigned n = 0; n < COUNT; n++)
            if (received[p][n] != sent[!p][n]) finish("Payload mismatch (byte offset)", &ports[p], n);
    }
    finish("PASS", 0, 0);
}
