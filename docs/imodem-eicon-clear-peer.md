# I-Modem versus an Eicon profile 8 software peer

**Current result:** the opt-in clocked DTE path passes exact bytes in both
directions on independent offline calls. The experiments below document
the earlier UART failure and how it was separated from the ISDN link.
For the passing command, see [Clocked DTE qualification](#clocked-dte-qualification).

An offline cross-project test paired the local `Ie030002.nac` I-Modem
firmware with `modem-dsp-emu`'s `NativeBChannel` profile 8 implementation.
The in-process BRI switch handles Q.931 and joins them at the raw DS0:
there is no codec conversion, network, physical Eicon, or live PPP service
in this test. The Eicon host backend is not the card's original firmware.
The probe explicitly preserves the erased-flash fixture; its command UART
format does not determine the clocked synchronous DTE payload format.

The I-Modem ran `AT*V2=4` and `AT&W` in emulated flash only, then dialled
a local simulated number. It offered unrestricted digital `88 90` with
no low-layer compatibility element, selected B1, and returned
`CONNECT 64000/ARQ`. We injected distinct 64-byte printable witnesses
after that response, with the DTE's active UART framing. Printable bytes
avoid blaming a stored seven-bit DTE format for a high-bit mismatch.

| Run | I-Modem terminal → Eicon backend | Eicon backend → I-Modem terminal |
| --- | --- | --- |
| Simultaneous | Not found | Not found |
| Upstream only | Not found | Not sent |
| Downstream only | Not sent | Not found |

The Eicon profile 8 backend passed the same exact-byte control against
another instance of itself. In the overlap run the peer sent all 64
witness bytes, its transmit queue drained, and ~103k DS0 octets were
delivered after injection. The I-Modem's outbound stream was largely
`0x7e` and `0xff`. This establishes a connected circuit under test, not
transparent payload transfer or a conclusive diagnosis of the framing.

Reproduce from the CourierEmu checkout:

```sh
.venv/bin/python -m tools.probe_imodem_eicon_clear Ie030002.nac \
  --eicon ../modem-dsp-emu --direction both
```

Use `--direction up` or `--direction down` to test separately. A failed
comparison returns status 1 and emits a JSON summary, including the
firmware and signalling results.

## Follow-up: separate signalling, DS0 delivery, and DTE

The manufacturer's [I-Modem Command Reference, Analog Synchronous
Applications](https://ads.usr.com/support/imodem/imodem-files/imodem-crg.pdf#page=201)
calls `*V2=4` clear-channel **synchronous** mode and specifies `&M1` for
async AT dialling followed by synchronous data. The original probe only
drove the asynchronous UART. The `--dte-mode sync` variant uses the
documented compound command and reaches plain `CONNECT 64000`, not
`CONNECT 64000/ARQ`. It still does not emulate or drive the synchronous
DTE pins, so it is a diagnostic control, not a valid synchronous payload
qualification.

The earlier &M1 call exposed a separate repeatable switch bug. While
the first call was active, the second TEI's SPID exchange generated
`RELEASE_COMPLETE` for reference 0. The test switch incorrectly dropped
reference 1's bearer. `BriNetwork` now changes call state and clears
T303 only for the tracked call reference, with tests for unrelated
messages and genuine call release. The fix lets the &M1 probe reach
its payload injection point on B1.

After that fix, in both experiments:

- All 64 bytes the independent Eicon backend sent were found in order
  in the Am79C30's actual clocked B1 input, while the guest routed B1
  to peripheral port Bd (MUX 1–6). The Eicon backend and simulated
  wire therefore delivered the downstream witness correctly.
- The guest's asynchronous UART received all 64 upstream bytes at its
  emulated UART boundary. That counter is not evidence that the guest
  application accepted or forwarded those bytes.
- Neither end received the other's app payload intact. B1 still
  contains mostly `0x7e` and `0xff` on the way out of the I-Modem.

Next: trace the active external synchronous DTE mode from firmware I/O
to the ASIC/DSP, then model that boundary rather than forwarding bytes
around the firmware. One concrete lead is the synchronous-only I/O
sequence at supervisor `0xa8483–0xa8500`: it programs ASIC ports
`0x02/04/06/08` and writes mode `0x3c` to `0x0c` around the
transition to data. This is a trace landmark, not yet a pin map.
Success means an exact bidirectional witness at the two application
endpoints, with no bypass and a fresh call reproducing the result.

```sh
.venv/bin/python -m tools.probe_imodem_eicon_clear Ie030002.nac \
  --eicon ../modem-dsp-emu --dte-mode sync
.venv/bin/python -m pytest -q tests/test_bri_call_reference.py
```

## Clock-control trace and a later-payload control

The external board programs identical 16-bit values to port pairs
`06/08` and `02/04`. The observed `&X0` call writes `0x013a`
to each pair and `0x3c` to `0x0c`. The associated far call takes
`AX=0x4d00` and queues that word for the DSP through the supervisor
mailbox ring. The other code branches pair `0x3d/0x4e00` and
`0x3e/0x4f00`, but `&X1` and `&X2` both returned `ERROR`
without dialling on this image. These alternatives are not qualified.
The [USR clock description](https://ads.usr.com/support/imodem/imodem-files/imodem-crg.pdf#page=199)
confirms that `&X0` makes the modem the source of timing, not how the
ASIC's pin mux is wired.

There is a second, separate transition after the CONNECT banner:
around instruction 30.84M the guest **leaves** its synchronous data
loop through `0xa7004`. It masks IRQ6, unmasks the UART on IRQ3, and
writes `0x40` to `0x0c` at `0xa7027`. The Q.931 B1 call stays up
for several more guest seconds, so line state does not date the end
of synchronous terminal mode. The later-payload control at 31.79M
therefore tests continued B1/DSP delivery after the supervisor has
exited that mode. A separate control at 30.09M, while `0x3c` was
still selected and before the supervisor abort flag, also delivered
all 64 bytes into the DSP. Neither observation qualifies the DTE.

The I/O trace also shows that the harness returns zero for the
`0x0c` read in the firmware's read/modify/write sequence. A temporary,
out-of-tree control with plain last-write readback changed those values
but did not prevent the same hangup (even without witness injection).
It is not a production model. Next, trace the DSP's `0x4d` handler
and pin/clock routing; the PIC write and clock programming can serve
as timing landmarks, not as triggers to bypass the guest.

```sh
.venv/bin/python -m tools.probe_imodem_eicon_clear Ie030002.nac \
  --eicon ../modem-dsp-emu --dte-mode sync --trace-dte-control \
  --post-connect-instructions 2000000
```

The trace records observed reads/writes without modelling the missing
peripheral. It reports the resume PC, which for `OUT` is the address
of the instruction immediately following it.

## The witness enters the running DSP

The resident dispatcher at `0x85d9–0x85e0` indexes the observed command
table at `0x88d5 + tag`. Tags `0x4d/0x4e/0x4f` all target `0x8406`
in this resident. The executed `0x4d` path sets vector cell `0x61`
to `0x8373` (a bare interrupt return) and jumps through `0xeb64`,
which points cells `0x65` and `0x68` to `0x8352` and `0xeb60`,
respectively. All three target words were confirmed live when the witness
arrived. This is a DSP interrupt-mode transition, not a command that
specifies the external board's individual clock pins.

The active receive ISR reads the DSP serial receive register DRR at
`0x836d` and stores its accumulator to the firmware buffer at `0x836e`.
All 64 Eicon witness bytes appeared consecutively and unchanged in the
**high byte of the words the ISR reads**, not just in a host queue.
A separate control with native bearer and PCM batching both disabled
saw the same full witness. In another trace, the overlay's `0xeb3f`
store received the same 64 bytes bit-reversed in the low byte, consistent
with the `0xeb39–0xeb3f` path calling the bit reversal at `0xeb55`.
Its next indirect target was `0x81ae` for this run. Thus both the
receive register path and DSP handling after it are active. Neither
terminal gets the other's bytes. Next, follow the paired buffer and
output path after that store and correlate the ASIC pin/clock mux;
do not substitute another B1-to-terminal forwarding path.

```sh
.venv/bin/python -m tools.probe_imodem_eicon_clear Ie030002.nac \
  --eicon ../modem-dsp-emu --dte-mode sync --trace-dte-control --trace-dsp-rx \
  --post-connect-instructions 2000000
```

The result remains exit 1 because the endpoint check fails. The
`dsp_rx_at_guest_isr` report distinguishes the two word lanes and
reports any full capture-ring drains. On the native run there were
1,606 captured words and zero full drains, with the exact 64-byte
marker starting at index 3. The DSP trace is pinned to this image
because its program counters are firmware specific.

## What makes the supervisor exit synchronous mode

The board trace previously read the write of `0x0c = 0x40` as a
possible data-mode start. The master PIC masks and exit branch show the
opposite. A no-patch guest-memory watch found the abort flag already
set by instruction 30.445M, before the 30.84M exit. The preceding
instruction at `0xa467c` sets it because 11 consecutive supervisor
system ticks saw zero DSP service interrupts. Earlier control tasks
continue running until the original guest exits the loop.

The native DSP executes `0xeb60` via its timer vector after command
`0x4d`, stopping the on-chip timer (TCR bit 4). The timer expiration
counter freezes although the DSP still receives frames and toggles XF.
The current model only drives supervisor IRQ13 from DSP timer expiry.
In a controlled **out-of-tree diagnostic**, routing actual DSP XF
falling edges to IRQ13 only while `0x0c = 0x3c` meant the original
supervisor watchdog was never tripped, and the call stayed active for
the full 135M-instruction budget. Routing the same edges to IRQ6 alone
did not prevent the exit. These trials are evidence that the model
needs another service source in this mode. They do not prove the
physical I-Modem's XF-to-IRQ13 gate wiring.

The guest's IRQ6 handler at `a400:120a` polls ASIC status port `0x00`.
It reads receive bytes and writes transmit bytes through `0x0a`, and
adjusts its separate clock divisors through ports `02/04` and `06/08`
with small corrections based on the guest's RX/TX buffer levels.
The nominal divisor `0x013a` is consistent with a divide-by-315
clock from 20.16 MHz (64 kbit/s), but those corrections and the clock
phase matter. An exploratory clocked port shim stopped the early
hangup and recovered downstream bytes from the actual firmware
`OUT 0x0a` instructions (bits reversed relative to the wire), but
dropped bytes and did not pass the bidirectional qualification.
No guessed interrupt bypass or byte shim has been enabled in production.

## Clocked DTE qualification

`--clocked-dte` selects a byte-boundary model of the external board
for Ie030002's `&M1/&X0`, 64-kbit/s clear channel only. The firmware's
clock-mode writes open and close the port. Independent TX and RX
clocks use the guest's two divisor register pairs, retaining fractional
phase between bytes. Completing a byte latches the relevant ready bit
and raises the original supervisor IRQ6. A busy holding register is
not overwritten. In this mode real DSP XF edges supply the alternate
IRQ13 service source. The tighter supervisor
poll gives IRQ6 time to drain each transfer. At the terminal boundary,
the model reverses bits in the byte register to match the ordering
observed through the original firmware.

The terminal drives and receives bytes **only** through the guest's
synchronous registers. The guest uses its real serial and DSP code
to carry them, and the Eicon peer sees them over B1; no helper passes
payload between those endpoints. The async UART still does AT
commands, but accepts zero bytes of the test payload. The original
UART-only sync diagnostic remains available without `--clocked-dte`.

```sh
for seed in first second; do
  .venv/bin/python -m tools.probe_imodem_eicon_clear Ie030002.nac \
    --eicon ../modem-dsp-emu --dte-mode sync --clocked-dte \
    --post-connect-instructions 2000000 --all-octets --payload-blocks 16 \
    --payload-seed "$seed" || break
done
```

The check demands both exact witnesses and an active synchronous call at
the end. With a fixed 8 kHz clock, both 4,096-byte trials inserted one idle
octet upstream after byte 1,885. Honouring the guest's separate divisor
writes fixed it: on the final model, three fresh calls passed 4,096 exact
bytes in each direction with different binary witnesses, two with the
native bearer and one with the Python path
(`COURIER_NATIVE_BEARER=0 COURIER_PCM_BATCH=0`). Each witness comprises
16 distinct permutations of all 256 octet values. All calls returned
`CONNECT 64000` and were still active at the end of the test budget;
none accepted any of the payload through the UART.

This is an offline emulator-to-software-peer result. It does not validate
an Eicon physical card, PPP service, electrical clock edges, external
clock modes, or 56-kbit/s service. No live calls were made.

### Sustained transfer

Two additional fresh native-backed calls passed **65,536 consecutive
octets each way**, simultaneously, using different binary witnesses.
Both calls remained active with no queued bytes left at the peer.
Two 16,384-octet controls also passed, one with native bearer batching
and one with the Python bearer path and batching disabled. The stress
test checks the whole contiguous sequence, not just payload counts or
individual blocks found somewhere in the stream.

```sh
.venv/bin/python -m tools.probe_imodem_eicon_clear Ie030002.nac \
  --eicon ../modem-dsp-emu --dte-mode sync --clocked-dte \
  --post-connect-instructions 2000000 --all-octets --payload-blocks 256 \
  --payload-seed stress
```

The 256-block ceiling matches the Eicon backend's 65,536-octet send
queue. A failure reports the longest matching prefix using a binary
search so a bad long run does not spend more time comparing than
testing.

Optional `--check-hangup` keeps the exact payload criteria, then asks
the simulated far end to send a normal Q.931 DISCONNECT. This mode
requires the bearer to clear, the original firmware to report
`NO CARRIER`, and a fresh UART `AT` to return `OK`. One more fresh
65,536-octet call passed this check; command mode returned about
7.2 **guest** seconds after requesting release. This is not a physical
Eicon or a live PPP test.

`--check-redial` adds another AT-dialled call after the recovery check,
without recreating the emulator or the Eicon peer. The second call
has a separate 1,024-byte binary witness in each direction. The first
trial that injected on the second CONNECT result missed upstream bytes.
A delayed control passed. The probe now also waits for the original
firmware to unmask synchronous IRQ6 and mask the asynchronous UART IRQ3
before injecting. With that gate, both calls passed without an added
post-CONNECT delay: 4,096 exact bytes each way on the first call and
1,024 on the second. A CONNECT banner alone is not a data-ready indication.

```sh
.venv/bin/python -m tools.probe_imodem_eicon_clear Ie030002.nac \
  --eicon ../modem-dsp-emu --dte-mode sync --clocked-dte \
  --all-octets --payload-blocks 16 --check-redial \
  --post-connect-instructions 0 --payload-seed same-boot
```
