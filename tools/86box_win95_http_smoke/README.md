# Native Windows 95 PPP / HTTP smoke benchmark

This guest executable uses the original Windows 95 Dial-Up Networking RAS API
and Winsock 1.1. It is not a serial terminal or a synthetic PPP client. It dials
the preconfigured internal Courier, downloads two deterministic binary files,
writes them to the guest's disk and hangs up. The host verifier reads the
actual stopped guest filesystem and checks every byte.

**Use only an isolated disposable guest with a virtual telephone line.**
The example phone number, credentials and documentation-only IP
address are test literals. No guest NIC, external SIP trunk or real phone
line should be attached. Bring your own licensed guest disk and modem firmware.

## Build

With MinGW-w64 on a modern host:

```sh
i686-w64-mingw32-gcc -march=i486 -mno-sse -mno-mmx \
  -ffreestanding -fno-builtin -fno-stack-protector -Os -nostdlib \
  -Wl,--entry,_start@0 -Wl,--subsystem,windows:4.0 \
  autodial.c -o DLTEST.EXE -lkernel32 -lwsock32
```

The executable imports only KERNEL32 and WSOCK32 statically and loads
RASAPI32 dynamically. It uses the Win95-era ANSI RASDIALPARAMS layout
(0x41c bytes, before the later extensions), falling back to the larger
layout only if the API reports invalid size and did not make a handle.

## Guest and server

- Install the original USR driver in Win95, verify the internal Courier is
  detected at COM2/IRQ3, set DTE 115200, and create a DUN connection named
  `courier lab` to the isolated number `5551234`, PPP/PAP `ppp` / `ppp`.
- For a TCP/IP-only test, disable the entry's optional **Log on to network**
  setting (not PAP). If the older guest still prompts for Microsoft
  Networking after PPP connects, cancel that optional login; it is not
  required for the local HTTP test. On the tested image this step was manual.
- Copy DLTEST.EXE into Startup in a **clone** of the prepared guest. Retain
  original files separately: the test overwrites C:\HTTPTEST.LOG,
  C:\FILE16.BIN and C:\FILE64.BIN. Start at normal emulation speed before
  the program begins the call. It waits 10 guest seconds after launch.
- Run the signal-aware 86Box COM socket and CourierEmu line bridge to a
  v90modem answerer; see the 86Box integration documentation. Use 10 ms
  G.711 line frames, native 403 firmware board 2, 8N1. No external audio
  or prerecorded handshake.
- The host PPP server (see cryan209/modem-dsp-emu tools/ppp.py and
  tools/usernet.py) must offer PAP and IPCP, guest IP 100.64.0.2. Attach
  `LabNet(output_dir)` from localnet.py as its network backend. It refuses
  everything except TCP to 192.0.2.1:8080, maps that to an ephemeral
  loopback HTTP server, and serves only the two deterministic files.
  It clamps the receive window consistently to 8192 for comparisons.
- Wait for both HTTP connections to close and allow the guest to finish
  writing its log and call RasHangUpA before stopping the clone. Do not
  count HTTP GETs or CONNECT as a test pass.

## Verify

```sh
python3 verify.py /path/to/stopped-test-disk.img
```

The verifier supports a raw MBR disk with one FAT16 partition. It reads
the partition start from the MBR and follows FAT chains; it does not mount
or write to the disk. It checks RAS dial and hang-up results, both completion
records and the SHAKE256-generated expected bytes. It exits nonzero on
incomplete or wrong data. `--manual` permits earlier manually dialled logs.

Keep guest elapsed time separate from host wall time, per-process CPU
time and sample-derived modem line time. If different CPU loads yield
different timings, avoid attributing that difference to a source change.
