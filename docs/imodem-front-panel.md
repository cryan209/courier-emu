# Courier I-Modem front-panel I/O

This is a guest-I/O map for the tested external I-Modem firmware
`Ie030002.nac` (SHA-256
`3f9a7aa8033323c28eebfee950b53267a67b7ad9141ebf30271918d0babbe358`),
not a measurement of the LEDs on a physical board. It does not change
the analogue Courier's separate panel map.

## Observed on the port 0x100 path

| Indicator | Mask | Evidence |
| --- | --- | --- |
| NS (network status) | `0x01` | With the DSP running, it alternates when the line is down and stays set with the simulated BRI line up at idle. This is the observed logical bit, not a verified amber/green decode. |
| AA (auto-answer / ring) | `0x04` | `ATS0=1` sets it and `ATS0=0` clears it; incoming ALERTING also starts changing this output. |
| B1 | `0x10` | Guest selected B1 for both 3.1 kHz audio and unrestricted digital calls. B1 activity starts around connect and ends after the simulated switch clears the call. |
| B2 | `0x40` | A simulated incoming speech call to the handset number connected on B2 while a data call occupied B1. The bit stayed set and cleared after the second call was released. A RAM-only mode pulse independently confirms the mask. |

A set bit is the active logical phase in these traces. Do not assume this
is the voltage polarity at the LED pin. CD, RD, SD, DTR, MR, RTS, CTS,
SYNC and ARQ/FAX are **not** decoded here. In particular, `AT&C0` and
`AT&C1` both return OK but do not isolate a CD bit on port `0x100`.

## Firmware driver and timing

At `0xabf4b`, the firmware updates two bearer lamps using mode bytes
`2600:e3ad` (B2) and `2600:e3ae` (B1). Mode 0 turns the lamp off, mode 7
holds it on, mode 8 is the slow blink, and other nonzero modes take the
fast branch. In the tested image the software uses reload counts 20
and 3, respectively. The four helpers at `0xabf07`, `0xabf18`,
`0xabf29` and `0xabf3a` use logical signal IDs `0x402d` and
`0x102d` on the tested path. If bit 2 at `2600:c8f1` is set, the
helpers select `0x022f` and `0x8028` instead. That alternate board
route was not validated and should not reuse this port map.

The digital call set mode 10. While the call was up, the measured spacing
between consecutive logical edges was about 1.5 million retired
instructions, versus 10 million between steady slow-blink edges in a
longer audio control. The [USR manual](https://support.usr.com/support/2332/2332-files/2332-unkg-Manual.pdf#page=63)
gives the physical display behavior; do not claim that the emulated
instruction clock reproduces its real blink rates or LED colors.

The NAC GUI worker forwards the decoded states through a separate lamp
pipe. B1/B2 blink modes come from the firmware mode bytes; the NS blink
is detected from repeated guest-I/O edges. AA shows the instantaneous
guest output. The browser animates blink modes separately from its polling
interval. Unmapped lamps and unverified firmware or board revisions stay
unknown. The B2 overlap is verified in emulation, not on a physical unit.
The GUI still does not set up I-Modem BRI/SIP calls.

## B2 with B1 already occupied

The overlap probe holds an unrestricted data call on B1. It then offers a
speech call on B2 to the modem's second, analogue-handset directory number,
on the same D-channel link but with a separate call reference. The guest
returns ALERTING and sends CONNECT after the emulated handset goes off-hook.
CONNECT does not repeat the channel ID. The guest's Am79C30 MUX programming
confirms the channel instead: B1 stays on Bd (route 1–6) while the second
call adds Ba–B2 (route 3–2).

During the overlap the guest puts B2 in mode 7 (steady) and B1 in mode 10
(fast blink). Port `0x100` alternates between `0x55` and `0x45`: B2
stays set while B1 blinks. The switch clears only the second call, and the
guest removes the B2 route and clears the `0x40` bit while B1 stays active.

An explicit B2 offer to the **same data number** instead returns Q.931
cause 17 (user busy), with no B2 lamp. The single-call B2 offer from the
earlier test still connects on B1. This verifies a supported two-call
case, not automatic allocation for any second data call or a test of
speech payload through a physical handset.

## Reproduce offline

Run from the repo root with the local NAC image and a working native DSP
build. The probe uses an in-process ISDN peer, no live connection, and
does not load or save the normal flash/NVRAM file.

```sh
.venv/bin/python -m tools.trace_imodem_panel Ie030002.nac off
.venv/bin/python -m tools.trace_imodem_panel Ie030002.nac idle
.venv/bin/python -m tools.trace_imodem_panel Ie030002.nac at
.venv/bin/python -m tools.trace_imodem_panel Ie030002.nac audio
.venv/bin/python -m tools.trace_imodem_panel Ie030002.nac data
.venv/bin/python -m tools.trace_imodem_panel Ie030002.nac data --offer-channel 2
.venv/bin/python -m tools.trace_imodem_panel Ie030002.nac b2-synthetic
.venv/bin/python -m tools.trace_imodem_panel Ie030002.nac b2-overlap
.venv/bin/python -m tools.trace_imodem_panel Ie030002.nac b2-busy-control
```

Expected controls: the digital call produces `0x01 ↔ 0x11` then returns
to `0x01`; the B2 stimulus produces `0x01 → 0x41 → 0x01` without
placing a call. The latter modifies only the running emulator's RAM and
is restricted to the image hash above.
