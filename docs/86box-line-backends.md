# CourierEmu in 86Box: telephone line backends

Design note: 25 December 2026. This records the upstream v90modem comparison,
the existing Courier integration and a proposed way to make its telephone
connections selectable in 86Box. The built-in modem since has a line choice with
v90modem and a local ISP behind it, other 86Box machines, or SIP, see [86box-serial.md](86box-serial.md). **The
rest of what is described below is design work.**

## What upstream 86Box does

86Box's [modem improvements PR #10131](https://github.com/86Box/86Box/pull/10131)
merged an embedded copy of v90modem and a subset of SpanDSP. It deliberately
does not include the standalone v90modem SIP stack. There are two distinct
paths:

| 86Box device | Where modulation happens | Network after training |
| --- | --- | --- |
| Serial modem (`src/char/char_modem.c`, `modem_sound.c`) | A pair of v90modem instances performs the handshake; CONNECT follows the training result. | The emulator's TCP/Telnet or local IP data backend carries bytes directly. |
| Si3036/MC'97 softmodem (`src/device/modem/modem_softmodem.c`) | The guest driver generates line samples through the codec; a digital v90modem instance exchanges samples throughout the call. | Decoded data passes to the phonebook-routed TCP/Telnet or PPP/SLIP/RAS/SLiRP machinery. |

The latter is the closer model for CourierEmu: the modem is a real DSP at the
analogue edge, not an AT interpreter followed by a byte socket. Its bridge
header, `src/device/modem/v90modem/v90modem_bridge.h`, provides call start/end,
8 kHz sample-block processing, decoded-data callbacks, buffered payload input
and DTMF detection. The telephone layer supplies regional call-progress tones
and resamples the codec's rate (for example 9.6 kHz) to the 8 kHz bearer.
The embedded implementation uses emulated media time.

See the [bridge introduction](https://github.com/86Box/86Box/pull/10131)
and [follow-up #10276](https://github.com/86Box/86Box/pull/10276) for the
dial-in and line-reset fixes. The relevant upstream files can be found in
[the modem directory](https://github.com/86Box/86Box/tree/master/src/device/modem).

## What CourierEmu already does

The current 86Box 7.0 integration lives in
[the courier-modem-v7 branch](https://github.com/cryan209/86Box/tree/courier-modem-v7)
of the fork. The host PC accesses either a COM-connected Courier external modem
or the TL16PNP550A-style internal ISA card. The Courier worker runs separately
and communicates over a signal-aware, loopback-only TCP serial cable (or a
Unix socket where supported). See [86box-serial.md](86box-serial.md) for the
record format, firmware-controlled speaker and lamp states.

The 86Box device's current connection settings are host and port (plus the
internal card's model selection); line/backend selection remains on the
Courier process's command line. No second AT parser is inserted by 86Box.
The existing line facilities are:

| Facility | Implementation | Current scope |
| --- | --- | --- |
| Simulated telephone exchange | [`courier_emu/exchange.py`](../courier_emu/exchange.py) | Off-hook, decoded in-band DTMF/pulse dialing, number routing and dial/ringback/busy tones. Not a complete ISP by itself. |
| Analogue SIP/RTP | [`courier_emu/ata.py`](../courier_emu/ata.py) (`SipLine`), [`courier_emu/sip.py`](../courier_emu/sip.py), [`courier_emu/rtp.py`](../courier_emu/rtp.py) | Existing UDP SIP and G.711 PCMU/PCMA bearer with DTMF routing, rate adaptation and media pacing. See [the analogue SIP design](ata-sip-line.md). |
| Virtual line to a peer | [`courier_emu/line.py`](../courier_emu/line.py), `LinePeerSession` in [`ata.py`](../courier_emu/ata.py) | Local framed audio and line state; `--exchange-line-peer` can route the exchange to another emulator. |
| I-Modem digital bearer | [`courier_emu/bearer_sip.py`](../courier_emu/bearer_sip.py) | Separate ISDN/B-channel PCM path; same-law 8 kHz G.711 octets need no resampling or companding conversion. See [imodem-bearer-over-sip.md](imodem-bearer-over-sip.md). |

The analogue SIP CLI is already accessible while using the serial cable. For
example (substitute a locally supplied legal ROM, actual configured PBX and
account; set the password through the environment before launching):

```sh
./courier run courier-board.rom --serial-socket 127.0.0.1:3368 \
  --nvram-fixture idsdl403 --board-id 2 --dip-preset default \
  --dsp-batch 1024 --exchange \
  --sip-server pbx.example.net:5060 --sip-username courier \
  --sip-password-env COURIER_SIP_PASSWORD --sip-codec pcmu \
  --sip-target 'sip:{number}@{server}'
```

This is a composition of existing options, not a fresh end-to-end 86Box 7 SIP
qualification. The available SIP features vary by board/line path; do not treat
the old minimal dial-out description, I-Modem SIP registration/inbound
support, or the GUI's present outbound controls as interchangeable.

## Proposed architecture

Keep the Courier's firmware and hardware emulation the authority over
the guest-visible serial/data path. A line backend controls only the telephone
loop and media. In particular, never switch to direct guest TCP data after
CONNECT; ongoing training, payload modulation, LAPM, compression, retrains,
speed shifts and hangup must still pass through the Courier DSP.

```text
 guest DOS/Windows apps, DUN, modem driver
                 |
      86Box COM UART / ISA PnP card
                 |
      serial data + DTR/RTS/CTS/DSR/RI/DCD
                 |
    CourierEmu: 80186 + C5x + original firmware
                 |
        DAA/codec + modelled telephone loop
                 |
       selectable sample/line backend
           /              |              \
  Local ISP          SIP/RTP          Virtual line
  digital peer       G.711/PBX         another modem
  v90modem           remote modem      line-link
  + PPP/data
  + host network
```

The **serial socket is not the phone line**. The two interfaces carry different
things: serial bytes and modem pins on the guest side; bidirectional waveform
samples, hook/ring events and telephone dialed digits on the line side.

### Configuration and routing

Add a line-backend selector for both external UART and internal ISA choices:

| Proposed mode | Configuration | Ownership |
| --- | --- | --- |
| External managed process (existing default) | Serial host/port or local socket | No change to an already running Courier worker. |
| Local ISP | Phone number(s), region/law, digital peer and PPP/network profile | A local v90modem answers genuine PCM with DTE bytes handed to a PPP/network service. |
| SIP/PBX | Server, account, credential reference, target URI template, G.711 law, local signaling/media ports, region | The Courier line adapter dials the number decoded from its firmware-generated tones; remote call state controls ringback/answer/hangup. |
| Virtual line | Local peer socket, listen/connect role and number routing | A real peer controls answering; it is not a timed CONNECT. |
| Line only | Disconnected, quiet, dial tone/ringing | Useful for firmware/AT tests without a remote modem. |

Reuse the existing Courier flags/configuration and GUI conventions rather than
creating another set of independent SIP options. The first workable 86Box
implementation can use an explicit managed worker launcher/profile, or connect
to a previously configured worker. Keep the existing unmanaged mode compatible.
An eventual native embedding is a separate performance choice, not a condition
of adding the telephone modes. Never pass SIP passwords on the command line,
write them in ordinary VM configuration, or include them in logs. Only allow
the unauthenticated serial/media sockets on loopback or local Unix sockets.

The shared backend boundary should cover call start/routing, incoming ring
(where supported), answer, status/failure, hangup and bounded bidirectional
sample blocks. Treat these as responsibilities, not a second AT interface.
A SIP dialog's 200 OK is remote answer supervision, not a modem CONNECT.
The firmware determines carrier and the guest sees its actual DCD and result
code. A hung-up or unplugged guest must not leave an orphaned call. Do not
silently change the live backend mid-call; apply a profile change at idle.

### Clocking and local ISP

The local peer can operate on the emulated line clock, with samples exchanged
in bounded, synchronous blocks (normally 160 samples/20 ms at 8 kHz; accept
shorter blocks for deterministic tests). Use the existing codec/rate-converter
path for analogue boards, preserving the selected law and exact sample counts.
The I-Modem's native 8 kHz digital bearer needs a separate, byte-exact path.

SIP runs on a real network clock. Reuse the existing RTP timestamp/playout,
resampling, reserve and pacing implementation; never make RTP timestamps
depend on fluctuating PC emulation throughput or invent/repeat samples to
hide missed deadlines. Count active under/overruns, loss, late media, jitter
and resampler ratios, and record PCM at the boundary. Use only transparent
G.711 for the high-speed modem path: no VAD/CNG, transcoding or voice
enhancement. Historical gain, filter and buffer settings must be measured,
not assumed interchangeable between analogue and digital boards.

The local ISP is a genuine answer-side modem, behind which PPP terminates
and IP packets can route to a local SLiRP/host network service. The standard
86Box network stack is a candidate for reuse on the decoded-data side; the
native v90modem bridge is a useful reference for its buffering and clock
interface, not a replacement for the Courier hardware. First use an external
v90modem digital peer and the already demonstrated PPP harness, then expose a
convenient built-in/managed profile. This avoids rewriting the validated
sample path merely to make it look like the upstream device.

## Evidence and implementation order

- 86Box 7 current branch: ISA and serial-PnP enumeration, resets/reconnection,
  firmware-derived lamps and speaker, and Windows 95 Phone Dialer are verified
  to the extent documented in [86box-serial.md](86box-serial.md). Do not
  transfer the 6.0 data qualification to 7.0 without a fresh test.
- Earlier 86Box 6 integration: real Windows 95 DUN negotiated V.90 52,000 /
  31,200 bit/s with v90modem and LAPM; PAP and IPCP succeeded and 16/64 KiB
  HTTP downloads were read from the guest disk byte-exact.
  [Performance and payload evidence](86box-timer-performance.md).
- A complete managed local-ISP profile, a new 86Box 7 SIP call and incoming
  SIP call supervision on every supported board remain unqualified.

Suggested order:

1. Document and exercise the current external-worker CLI for each line
   mode; prove existing serial/cable behavior across guest reset and worker
   reconnect. Make the backend profile and options portable across PC models.
2. Add backend selection/launch configuration without changing the wire
   protocol or original firmware. Validate invalid profiles and port conflicts
   without starting calls; keep unmanaged mode as default.
3. Qualify local ISP with Win95 DUN on the current 7 branch, using the existing
   digital answerer and PPP; compare 16/64 KiB and larger random downloads,
   bidirectional binary payload, negotiated rates and FCS/LAPM errors.
4. Qualify a controlled SIP call to a private test PBX, comparing both G.711
   laws, raw RTP/sample pacing, remote busy/no-answer, cancellation, remote
   hangup and redial. Do not alter unrelated ATA/production PBX settings.
5. Test a second Courier/softmodem over virtual line; add inbound ringing where
   the selected line supports it. Then repeat on Win3.1/DOS and on Linux and
   Windows hosts. Do not declare an interoperability pass based on CONNECT
   alone.

The end goal is one intuitive 86Box modem configuration that can dial a local
simulated ISP, a real PBX or another emulated modem while keeping the original
Courier DSP and firmware active for every bit of the call.
