#define WIN32_LEAN_AND_MEAN
#include <windows.h>

static char report[4096];
static char *end = report;
static void add(const char *s) { while (*s && end < report + sizeof(report) - 1) *end++ = *s++; }

static void tx(HANDLE port, const char *label, const char *cmd) {
    DWORD count;
    char rx[256];
    add(label);
    PurgeComm(port, PURGE_RXCLEAR | PURGE_TXCLEAR);
    if (!WriteFile(port, cmd, lstrlenA(cmd), &count, 0)) add("write failed");
    else if (!ReadFile(port, rx, sizeof(rx), &count, 0)) add("read failed");
    else {
        if (!count) add("[no response]");
        for (DWORD i = 0; i < count; i++) {
            char c[2] = {rx[i], 0};
            if (rx[i] == '\r' || rx[i] == '\n') c[0] = ' ';
            else if (rx[i] < 32 || rx[i] >= 127) c[0] = '?';
            add(c);
        }
    }
    add("\r\n");
}

void start(void) {
    static const DWORD speeds[] = {115200, 57600, 38400, 19200, 9600, 2400};
    HANDLE port = CreateFileA("COM3", GENERIC_READ | GENERIC_WRITE, 0, 0, OPEN_EXISTING, 0, 0);
    COMMTIMEOUTS times = {250, 0, 2200, 0, 2200};
    if (port == INVALID_HANDLE_VALUE) {
        wsprintfA(report, "Cannot open COM3, error %lu", GetLastError());
        MessageBoxA(0, report, "Win95 Courier probe", 0);
        ExitProcess(1);
    }
    SetCommTimeouts(port, &times);
    for (unsigned i = 0; i < sizeof(speeds)/sizeof(speeds[0]); i++) {
        char line[64];
        DCB d = {sizeof(d)};
        if (!GetCommState(port, &d)) break;
        d.BaudRate = speeds[i]; d.ByteSize = 8; d.Parity = NOPARITY; d.StopBits = ONESTOPBIT;
        d.fBinary = TRUE; d.fParity = FALSE; d.fOutxCtsFlow = d.fOutxDsrFlow = FALSE;
        d.fOutX = d.fInX = d.fDsrSensitivity = FALSE;
        d.fDtrControl = DTR_CONTROL_ENABLE; d.fRtsControl = RTS_CONTROL_ENABLE;
        wsprintfA(line, "%lu: ", speeds[i]);
        if (!SetCommState(port, &d)) { add(line); add("SetCommState failed\r\n"); continue; }
        Sleep(200);
        tx(port, line, "ATV1Q0\r");
        tx(port, "  ATI3: ", "ATI3\r");
    }
    CloseHandle(port);
    MessageBoxA(0, report, "Win95 Courier probe", 0);
    ExitProcess(0);
}
