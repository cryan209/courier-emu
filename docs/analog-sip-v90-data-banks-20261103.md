# Analog Courier V.90: finite-bank scheduling repair

## Status

**The current 7900 direct PPP answerer completed four exact 512-byte echoes on each of three V.90/LAPM calls**, at 53,333, 52,000 and 53,333 bit/s with original Courier 4.03 firmware. The [qualification](#7900-direct-ppp-at-v90-2026-11-29) includes the CLI profile, DTE streams, and wire training evidence.

The former 7900 menu answerer reported:

```
CONNECT 50666/ARQ/V90/LAPM/V42BIS
```

The independent answerer journal confirms:

```
/dev/ttyds1 CONNECT V90/LAPM/V42BIS/50666:TX/31200:RX
```

The complete BRI MODEM TEST LAB menu reached the emulated DTE without the corruption seen in the earlier normal-mode calls. This is carrier and readable application-output evidence, **not sustained exact duplex qualification**. The passive DSP trace shows subsequent renegotiation/retrain transitions; stability remains open.

That menu call used the isolated, opt-in level-conversion experiment described in [the earlier investigation](analog-sip-v90-20261102.md). Its gains also informed the 7900 direct PPP profile below. General SIP defaults still use normal gain.

The scheduling repair is now in `courier_emu/bridge.py`, with regressions in `tests/test_sip_data_batch.py`, and deployed only to `/root/courier-sip-20261102-113720`. The first repeat launcher skipped an unrelated, active 6314→7910 call through the shared gateway. That guard was too conservative: after the user clarified two-call capacity, a second 7910 call was admitted concurrently and the original call remained active. The second call connected at **31200/ARQ/V34/LAPM/V42BIS**, not V.90, and received the peer’s PPP LCP requests. Both PBX legs used A-law without transcoding; active RX underruns and receive rebuffers were zero. Thus the A-law control does not by itself fix 7910 V.90 fallback. Evidence is in `.artifact-archives/analog-sip-vmhost-v90-training-20261103-053043/`, including simultaneous-channel and postflight snapshots. No extra number or configuration change was needed for this concurrent admission.

## 7900 option 7 follow-up (2026-11-28)

The first call used the historical menu probe and reported
`CONNECT 31200/ARQ/V34/LAPM/V42BIS` at 47.838 s. The DTE stream
then contained ten FCS-valid PPP LCP Configure-Requests, all requesting PAP
(`c023`). The full 567-byte DTE capture contains neither the selection
prompt nor the `PPP READY` banner. The probe waits for the prompt before
sending `7\r`, so it sent zero post-dial bytes and verified zero ICMP
replies. The 7900 [lab change log](../../modem-dsp-emu/docs/mlppp_7910_20261104.md#790079207930-converted-to-shared-mlppp-members)
records the switch from the interactive answerer to dedicated shared-bundle
PPP listeners. The live DTE bytes establish the caller-facing behavior.
The physical answering tty could not be independently verified.

The run used an isolated CT 127 copy, original 4.03 firmware, the SIP
receive-bank scheduling repair, and the existing [DTE CTS gate](analog-v90-cts-continuity.md)
with `&H1`. It reused the earlier experimental level conversion, 5-ms
exchange frames, and 40-ms TX reserve. Asterisk reported A-law on both
legs. The worker reached 600 million instructions in 177.0 s and exited 0,
with zero active SIP receive-underrun samples, receive rebuffers, and UART
RX/TX overruns. A setup attempt exited before dialing because the isolated
copy lacked its native source path. Linking the snapshot's native
directory resolved the launch error.

The [run evidence](../artifacts/analog-sip-7900-ppp-20261128T005625Z/)
includes raw DTE captures, offline LCP verification, probe source, worker
and PBX reports, PCM recordings, and packet capture. The call ended at
its own bound. No peer configuration or other call was changed. All 88
focused local tests passed.

## 7900 direct PPP follow-up (2026-11-28)

The operator confirmed that 7900 now starts PPP immediately after CONNECT.
With the existing probe switched to direct mode, the experimental 5-ms
profile again connected at `31200/ARQ/V34/LAPM/V42BIS`. It completed PAP and
IPCP with client `10.254.104.14` and peer `10.254.104.13`. The probe queued
one 512-byte ICMP echo through the ordinary serial source. The worker exited
with a SIP receive-backlog error at 64.16 s, before any matching reply.
The saved Phase 2 decode contains A-law INFO0d from the peer and V.34 INFO1a
from the Courier. The [failed direct trial](../artifacts/analog-sip-7900-direct-ppp-20261128T010345Z/)
retains the exact DTE streams and worker traceback.

**The 20-ms retry returned 4/4 exact 512-byte peer echoes over V.34.**
The retry used the existing higher-headroom SIP snapshot, normal gains,
PCMA, and 8N1 with `&H1&M5&K0`. The Courier connected at
`31200/ARQ/V34/LAPM`. PAP and IPCP completed with the same address pair.
The ordinary DTE source sent each request only after the previous reply
arrived. Each payload contains every octet value twice with a
sequence-dependent offset, totaling 2,048 payload bytes in each direction.
Round trips took 2.14–2.17 s.

Offline replay paired all four FCS-valid requests and replies by identifier
and sequence, checked both IP addresses and both checksums, and matched all
512 payload bytes per reply. The full 2,449-byte DTE output matched the
firmware worker's byte count. The worker stopped after the fourth reply at
69.27 s and exited 0 with no PPP FCS errors, UART overruns, active SIP
receive underruns, or SIP receive rebuffers. RTP recorded one TX rebuffer.
The existing PPP and recovery suites passed 94 tests and four subtests.
The probe used the existing PPP client and CTS gate without a production
code change. CT 127 was returned to its stopped state.

V.90 remains open for this 7900 route. The retry's Phase 2 recording
contains CRC-valid A-law INFO0d from the peer and a Courier INFO1a
requesting V.90 at 11.465 s, followed by a V.34 request at 28.844 s on
the recording clock. The [retry capture](../artifacts/analog-sip-7900-direct-ppp-perf-20261128T010556Z/)
includes the DTE replay result, Phase 2 decode, audio and PBX observations.

## 7900 V.90 training follow-up (2026-11-28)

The live 7900 route still falls back before V.90 carrier. Each call used
ordinary DTE serial I/O and passed the replay check for four exact
512-byte peer echoes at the achieved V.34 rate.

| Caller profile and capture | CRC-valid INFO1a requests | CONNECT rate |
| --- | --- | --- |
| [10 ms, experimental level conversion](../artifacts/analog-sip-7900-v90-levels10-20261128T012213Z/) | V.90, then V.34 | 31,200 V.34/LAPM |
| [20 ms, normal gain, 2048-instruction training batch](../artifacts/analog-sip-7900-v90-trace2048-20261128T012439Z/) | V.90, then V.34 | 31,200 V.34/LAPM |
| [Normal 20 ms, `S54=48` masks 3200 and 3429 baud](../artifacts/analog-sip-7900-v90-s54-48-20261128T012659Z/) | V.34 | 26,400 V.34/LAPM |
| [Normal 20 ms, `S54=31` advertises 3429 baud only](../artifacts/analog-sip-7900-v90-s54-31-20261128T013039Z/) | V.34 | 21,600 V.34/LAPM |

The [training comparison](../artifacts/analog-sip-7900-v90-levels10-20261128T012213Z/phase4-comparison.json)
places the failure at the CPt exchange. The current peer sent valid Sd,
S-bar and Jd, advertised a four-point training constellation and shaping
lookahead of one, and progressed through DIL to Ri. The 10-ms caller
transmitted 106 CRC-valid 292-bit CPt repetitions visible in its PCMA
RTP, with a shaping lookahead of one. The peer held Ri for about four
seconds. Its captured downstream contains no confirmed barred-Ri
transition or subsequent TRN2d. The November 3 successful trace used a
different INFO0d and Jd, transitioned to TRN2d after Ri, and exchanged
both CPt and CP. The current peer's IPCP pair is consistent with the
lab's MultiTech 7900 provisioning. The answerer did not admit SSH, so
its physical port and its reason for staying in Ri remain unverified.

A separate 7930 control using the same normal-gain caller and PCMA
transport established `CONNECT 45333/ARQ/V90/LAPM` and completed PAP/IPCP
with peer `10.254.116.1`. Its first 512-byte echo timed out, so this trial
establishes a current V.90 carrier and PPP negotiation on 7930. The
[7930 capture](../artifacts/analog-sip-7930-v90-control-20261128T012836Z/)
retains the serial streams and transport report. All 71 focused SIP, DTE
and scheduling tests passed. No production code, firmware, or shared call
configuration was changed. CT 127 was returned to its stopped state after
the last test dialog cleared and the probe port was free.

### Transmit-level controls

The [whole-call transmit-level repeat](../artifacts/analog-sip-7900-v90-txunity-20261128T014303Z/)
kept the 10-ms timing and experimental receive gain and removed 5.79 dB
of caller transmit attenuation. The first CRC-valid local INFO1a
selected V.34, so the trial did not exercise CPt at the higher level. It
returned four exact 512-byte echoes at 31,200 V.34/LAPM.

Separately, the previously captured 292-bit CPt's codec-side RMS comes
to 5,297.9 using the V.90 Table 15 mixed-radix weights. The peer's
CRC-valid INFO0d advertised a −9 dBm0 maximum measured at the codec
output, which allows 5,684 RMS. The offered constellation is 0.61 dB
below that limit. [Power calculation](../artifacts/analog-sip-7900-v90-txunity-20261128T014303Z/reference-cpt-power.json)

The [first Ri-triggered trial](../artifacts/analog-sip-7900-v90-ri-unity-20261128T014540Z/)
preserved the attenuated probing level and armed the higher transmit
level only on a verified peer Ri pattern. The Courier requested V.90
and the peer sent four DIL sequences, compared with two in the reference
call that reached Ri. The trial fell back before Ri, leaving the switch
inactive, and replay verified four exact echoes over 31,200 V.34.
Maximum outbound packet spacing in the 15–27 s RTP sample window was
21.84 ms, with no timestamp gaps in the capture.

The [unchanged Ri-triggered repeat](../artifacts/analog-sip-7900-v90-ri-unity-repeat-20261128T014753Z/)
selected V.34 during Phase 2 with the higher level still inactive.
It again passed all four exact echoes at 31,200 V.34. The two gated
attempts therefore document variation before Ri and leave the effect
of higher gain during CPt unmeasured.

### Gateway-leg comparison

The [two-leg capture](../artifacts/analog-sip-7900-v90-gateway-20261128T015117Z/)
used the 10-ms level-converted profile. The scoped Asterisk observer
captured RTP only on the 7900 gateway leg's negotiated port. The
[byte audit](../artifacts/analog-sip-7900-v90-gateway-20261128T015117Z/gateway-audit.json)
matched 358,880 overlapping PCMA bytes toward the gateway and 360,000
toward the caller, with zero differences or timestamp gaps. The longest
observed outbound packet gap at the gateway leg was 33.60 ms.

The Courier requested V.90 and 7900 sent Ri for 4.077 seconds.
On the same gateway capture clock, outbound audio contained only
A-law zero slots for approximately the first 2.88 seconds of Ri.
The 3200-baud decoder recovered no CRC-valid CPt from this call.
This establishes that a caller-side training failure can occur before
CPt on the current route. In the earlier CPt-positive capture the
caller did transmit valid descriptors and the peer stayed in Ri.
The two-leg comparison rules out a PBX payload change in the observed
call. Gateway playout and the answerer's receive decisions are still
unobserved. The call fell back to 31,200 V.34/LAPM and all four exact
512-byte echoes passed offline replay.

### Matched Jd and DIL replay

The [short and long captures](../artifacts/analog-sip-7900-v90-dil-replay-20261128T015653Z/)
have identical downstream TRN1d and Jd bytes for the first 22,032
samples, up to the short call's final 12-sample Jd′. They also have
identical initial DIL bytes. The short capture switched to Ri after just
924 DIL samples (115.5 ms), compared with 26,730 (3.341 s) in the long
capture. On the gateway capture clock, the caller's outbound A-law zero
slots span the short peer's whole Jd, Jd′ and initial DIL.

The network-free replay ran the original 4.03 ROM from the same short
receive waveform. The DIL extension inserts 25,806 samples before Ri.
The Jd extension inserts 4,104 additional samples from the long capture
and uses that capture's corresponding terminal Jd′. The unchanged
short and long controls reproduced their live V.90 INFO1a times and
their respective absence and presence of a CRC-valid CPt.

| Replay input | Entered DSP receive mode `0843` | Valid transmitted CPt |
| --- | --- | --- |
| Short captured waveform | No | None |
| Short waveform with longer DIL | No | None |
| Short waveform with longer Jd | Yes | CRC `5e48` |
| Short waveform with longer Jd and DIL | Yes | CRC `a3b1` |
| Long captured waveform | Yes | CRC `a3b1` |

Both Jd-extended arms retain the short capture's original V.90 INFO1a.
The combined arm reproduced the long arm's decoded CPt descriptor,
including the constellation, shaping fields and CRC. These open-loop
trials show that the missing Jd continuation can account for failure
to emit CPt in the short capture. They do not test live negotiation or
the reason the answerer ended Jd while the caller's SIP bearer was
silent. That requires receive-side visibility at the gateway or
answerer. [Replay verification](../artifacts/analog-sip-7900-v90-dil-replay-20261128T015653Z/comparison.json)

### Physical answerer confirmation

Read-only SSH using the documented host account confirmed that the test
reaches `multitech-7900-b.service` on Eicon420, which opens
`/dev/ttyM7`. Its journal identifies the same PAP user and IPCP pair
`10.254.104.13:10.254.104.14`. The journal independently records
2,160 IP bytes each way in the gateway-capture call, consistent with
four 540-byte IP packets per direction. The installed chat establishes
`S109=1` before going into its answer wait.

The [answerer-only `S109=2` control](../artifacts/analog-sip-7900-v90-peer-s109-2-20261128T020302Z/)
tested V.90-only among the modem's 56K modes. A temporary private
mount for the idle ttyM7 service supplied the setting while leaving
the shared chat file intact. The Courier requested V.90, the peer
sent Ri for 4.080 seconds, and the capture yielded no CRC-valid CPt.
The direct PPP test then passed four exact 512-byte echoes at
`CONNECT 31200/ARQ/V34/LAPM`. The peer journal again accounted for
2,160 IP bytes in each direction. The trial did not establish V.90.
The override was removed, the original `S109=1` profile verified,
and CT 127 returned to its stopped state.

### ttyM7 diagnostic capabilities

The [guarded idle-port readout](../artifacts/analog-sip-7900-v90-ttym7-diag-20261128T020640Z/modulation.json)
identifies the device as Lucent ISI56128_MDM Central Site Data Modem
2.10V1. Register readback was `S38=200`, `S42=1`, `S108=1`,
`S109=1` and `S37=0`. The card's own
[MultiModemISI Hybrid guide](https://www.manualshelf.com/manual/multi-tech-systems/isihp-4s/multimodem-isi-hybrid-user-guide-isihp-2s-isihp-2u-isihp-4s-isihp-4u-isihp-4sd/page-99.html)
defines `S108=1` as A-law and `S109=1` as enabling both 56K modes.
This firmware returned `ERROR` to the `+MS` and `-V90` queries.
Generic Lucent command tables therefore do not establish a usable
rate override for this port.

Both pages of `ATI11` were collected after the listener had rearmed.
The last connection and its carrier and signal fields all read
`NA`, and the last PCM state pointer read `00`. An idle query yields
no training failure detail. To get that evidence, collect `ATI11`
at teardown while the test answerer still owns the serial line.
The service was restored to active after each idle-port inspection.

### ATI11 during PPP rearm (2026-11-29)

The [shell-invoked probe](../artifacts/analog-sip-7900-v90-teardown-shell-20261129T014509Z/)
queried `ATI11` on ttyM7 before the normal reconnect script initialized
the modem. The startup control returned both pages. The first invocation
after the call returned no serial data within the bounded read window.
Accordingly this hook did not preserve the last-call report. A diagnostic
must move earlier, while the call still has carrier or before pppd changes
the modem control lines.

This call requested V.34 in its captured INFO1a and returned four exact
512-byte peer echoes at 31,200 V.34/LAPM. An earlier attempt to bind the
temporary executable from `/run` prevented the idle listener from running
its connect script. The stock service was restored when that error was
observed, before the first trial reached the hardware. Both trials ended
without other calls being cleared. The stock service command and absence
of a diagnostic drop-in were verified after the second trial.

### ATI11 during LCP termination (2026-11-29)

The [first teardown trial](../artifacts/analog-sip-7900-v90-ati11-lcp-20261129T014904Z/)
added a bounded caller LCP close after the fourth exact echo and a temporary
pppd disconnect hook on ttyM7. The caller hit its two-second RTP transmit
queue limit 1.36 seconds after the SIP answer. The PCM recorder had written
3.42 seconds of audio while SIP had sent 65 RTP packets. The call ended
before modem CONNECT, so the PPP teardown hook produced no diagnostic.
The original listener command and empty drop-in list were verified after
restoration.

The [unchanged retry](../artifacts/analog-sip-7900-v90-ati11-lcp-20261129T015129Z/)
hit the same limit before CONNECT. In the [instrumented retry](../artifacts/analog-sip-7900-v90-ati11-paced-20261129T015355Z/),
the loop's next frame deadline was already 2.783 seconds overdue when
SIP answered. Re-anchoring that deadline at answer cleared the startup
transmit overflow. The Courier reached `31200/ARQ/V34/LAPM` and exchanged
LCP Configure packets. It then hit the receive queue limit before PAP or
any echo request. Peak pending receive audio was 15,980 of 16,000 samples
and the RTP transmitter recorded 199 rebuffer events. Both valid INFO1a
requests selected V.34. The ttyM7 disconnect diagnostic did not run.

`SipLine.service` now re-anchors an overdue line deadline only on the
transition to connected. Tests cover a stale deadline at answer, one
that is still in the future, and ongoing connected media. The focused
SIP, RTP, DSP scheduling and disconnect suites passed 103 tests.

The [20 ms normal-gain run](../artifacts/analog-sip-7900-v90-ati11-steady-20261129T015632Z/)
ran the exact source fix in an isolated copy and reached 31,200
V.34/LAPM without overflowing either queue. Three FCS-valid peer LCP
Configure-Requests reached the caller. The caller's Configure-Requests
received no acknowledgment and PAP did not start. The RTP sender
recorded 1,126 rebuffers and a maximum packet gap of 76.75 ms. By
comparison, the previous exact 20 ms run recorded one rebuffer. During
the slow trial, CT 127 was assigned only CPUs 4, 7, 10 and 11, whose
reported maximum frequency was 3.3 GHz. CPUs 0–3 have a reported
maximum of 4.4 GHz. This led to a controlled CPU-placement trial.

The [faster-core 10 ms run](../artifacts/analog-sip-7900-v90-ati11-fast-20261129T020113Z/)
used the pacing fix and the experimental level conversion. It recorded
three TX rebuffers and zero active receive underruns. Direct PAP and IPCP
completed over V.34/LAPM. Offline DTE replay verified four exact 512-byte
round trips, and the answerer independently counted 2,160 IP bytes in
each direction. The same serial trace contains LCP Terminate-Request and
the matching Terminate-Ack before the caller released the line.

The fast run initially requested V.90. The peer's 4.083-second Ri went
out without a confirmed barred-Ri or TRN2d. A scan of caller RTP and PCM
at both 3200-baud carrier choices recovered no CRC-valid CPt. The [caller
RTP spectrum](../artifacts/analog-sip-7900-v90-ati11-fast-20261129T020113Z/ri-upstream-spectrum.json)
was dominated by 2400 Hz and 1800 Hz tones starting before Ri and
continuing throughout it. The ttyM7 disconnect hook did run and recorded
zero response bytes to the guarded
escape sequence. An idle read confirmed `S2=43` and `S12=50`.
The stock listener was verified active with its original command. The
container's transient CPU mask was explicitly restored after Linux
normalized the list used by the restore guard.

An [offline gain replay](../artifacts/analog-sip-7900-v90-ati11-fast-20261129T020113Z/replay-gain/comparison.json)
fed the original 4.03 firmware the fast run's recorded caller input.
Two arms applied an additional +2.2 dB or −2.2 dB from Sd onward, with
timing and earlier samples held fixed. All three arms reproduced the
V.90 INFO1a at 11.307 s and emitted identical transmit samples across
the replay. DSP mode changed to `0053` at 20.790 s, over a second
before the recorded Ri, and never entered `0843`. No valid CPt was
emitted. This controls the receive level over that range for this
particular capture.

The [Ri-gated transmit trial](../artifacts/analog-sip-7900-v90-ati11-dtr-20261129T020759Z/)
detected Ri and removed 5.79 dB of caller transmit attenuation for
40,000 samples. The capture still contains no valid CPt or TRN2d. It
fell back to V.34/LAPM, verified four exact 512-byte echoes and matched
the LCP termination acknowledgment. During teardown, ttyM7 reported
DTR low for 800 ms while DCD and CTS remained high. The diagnostic
restored DTR high and left `ATI11` unsent because carrier was still up.
The CPU mask and stock listener were both restored.

The [four-capture Jd alignment](../artifacts/analog-sip-7900-v90-ati11-fast-20261129T020113Z/phase3-prefix-comparison.json)
compared codewords from the start of TRN1d. The two faster-core calls
shared 18,720 and 19,296 consecutive codewords with the CPt-positive
reference before their respective 12-sample Jd′. The reference continued
through 26,148 samples. In both faster-core calls the caller's PCMA was
at the A-law zero level for the 300 ms leading up to Jd′. The reference
had already sent a strong 1920 Hz component beginning about 72 ms before
Jd′. Together with the earlier matched replay, this places the short
calls' divergence at the Jd handoff, before the Ri gain switch could help.
The captured SIP legs do not explain what triggered the short handoff
at the answerer.

In a [matched replay of the first faster-core call](../artifacts/analog-sip-7900-v90-ati11-fast-20261129T020113Z/jd-continuation/comparison.json),
replacing the short Jd′ with the reference's remaining Jd and Jd′ added
7,416 samples (927 ms) ahead of the short call's original DIL. The original
4.03 firmware then entered DSP mode `0843` and emitted a valid CPt with
CRC `a3b1`. The short control did neither. This isolates the necessary
waveform continuation for that capture. The open-loop result stops at CPt.

The [carrier-drop trial](../artifacts/analog-sip-7900-v90-ati11-carrier-20261129T021233Z/)
also requested V.90, fell back to V.34/LAPM, and verified all four exact
binary echoes and the LCP termination acknowledgment. Its disconnect
hook held the ttyM7 descriptor with `CLOCAL` set. It observed DCD drop
8.614 seconds after starting, then sent `ATI11` on the same descriptor.
The modem returned no bytes during the three-second read. The receiver
decision that triggers the short Jd remains unobserved. The original
CPU assignment and listener were restored, and CT 127 was stopped.

### 7900 direct PPP at V.90 (2026-11-29)

The [reduced-buffer trial](../artifacts/analog-sip-7900-v90-low-latency-20261129T021730Z/)
connected to the stock ttyM7 answerer at `53333/ARQ/V90/LAPM`. It used
10 ms line frames, the tested level conversion, 20 ms RTP receive playout,
a 20 ms line receive reserve and a 40 ms RTP transmit reserve. The
experiment changed caller buffering, with the same direct PPP service,
account, and ordinary DTE path as the preceding faster-core tests.

The RTP capture has CRC-valid CPt and CP and the peer's TRN2d. The
original firmware's DTE CONNECT was followed directly by PAP and IPCP.
The [DTE replay](../artifacts/analog-sip-7900-v90-low-latency-20261129T021730Z/echo-verification.json)
verified every payload octet, both checksums, the peer and client IPv4
addresses, and all four request/reply sequence pairs. The caller used
`10.254.104.14` and received all replies from `10.254.104.13`.
The DTE trace contains the matching LCP termination acknowledgment. The
[stock answerer journal](../artifacts/analog-sip-7900-v90-low-latency-20261129T021730Z/answerer-journal.txt)
independently reports the same PAP/IPCP session and 2,160 IP bytes in each
direction.
The run reported zero PPP FCS errors, UART overruns, active receive
underruns, RTP receive late packets, and RTP timestamp gaps. The RTP
sender recorded 12 rebuffers during the full call.

The [CLI repeat](../artifacts/analog-sip-7900-v90-cli-latency-20261129T022135Z/)
used `run --exchange --sip-server HOST --sip-low-latency` with 10 ms line
frames and the same test gains (−5.61 dB receive, −5.79 dB transmit).
It reported `52000/ARQ/V90/LAPM`, sent and received the four exact echoes
and acknowledged LCP termination. RTP again contains valid CPt, CP and
TRN2d. The worker reports 160 receive playout samples, 160 additional
line receive samples and a 320-sample transmit reserve at 8 kHz. It
recorded zero active receive underruns, RTP missing samples, or UART
overruns and 54 sender rebuffers.
The [answerer journal](../artifacts/analog-sip-7900-v90-cli-latency-20261129T022135Z/answerer-journal.txt)
again records 2,160 IP bytes in each direction after PAP and IPCP.

In both [successful packet captures](../artifacts/analog-sip-7900-v90-cli-latency-20261129T022135Z/jd-alignment.json),
the caller transmitted a strong 1920 Hz component at least 110 ms before
Jd′. The previous faster-core failures were still sending A-law silence
near that boundary. Both successes used all three reduced buffers together.

The [normal-gain control](../artifacts/analog-sip-7900-v90-cli-normal-gain-20261129T022355Z/)
kept the low-latency setting and 10 ms frames. It requested V.90, then
fell back to `31200/ARQ/V34/LAPM`. The peer transmitted Ri for 4.074 s,
and the caller capture yielded no valid CPt. Four exact echoes still
returned over the fallback carrier. The successful 7900 profile includes
both the reduced buffers and the line attenuation.

The [fully configured CLI run](../artifacts/analog-sip-7900-v90-cli-complete-20261129T022647Z/)
used `COURIER_LINE_FRAME_MS=10`, `--sip-codec pcma`, `--sip-low-latency`,
and `--sip-line-attenuation-db 5.61 5.79`, with CTS enabled via `&H1`.
The worker implemented both buffer and gain settings. The archived
[command](../artifacts/analog-sip-7900-v90-cli-complete-20261129T022647Z/run/command.json)
and probe show the remaining caller settings. It reported
`53333/ARQ/V90/LAPM`, completed PAP and IPCP, and returned all four exact
512-byte peer echoes. The wire capture contains valid CPt and CP and the
peer's TRN2d. The [answerer journal](../artifacts/analog-sip-7900-v90-cli-complete-20261129T022647Z/answerer-journal.txt)
confirms the address pair, 2,160 IP bytes each way and the LCP shutdown.
The worker reported zero PPP FCS errors, UART overruns, active receive
underruns and RTP receive gaps. The transmitter recorded 13 rebuffers.

An unrelated call was Up in the PBX snapshot before the probe and
continued alongside it with zero reported packet loss. The stock 7900
listener remained active with its original command. The test container's
CPU assignment was restored before shutdown. Across the local test runs,
217 tests passed, including six socket tests rerun with localhost UDP
permission.

The general SIP defaults remain 60 ms RTP playout, 40 ms line receive
reserve and 150 ms transmit reserve when no environment override is set.
The complete 7900 run profile and capture include the separate gain and
line-frame settings. This qualification covers the requested bounded
exchange. Longer transfers require a separate run.

### Other direct PPP lines (2026-11-29)

The original Courier 4.03 probe used the qualified 7900 caller settings
for each number, including 10 ms frames, PCMA, low latency and 5.61/5.79 dB
receive/transmit attenuation. The probe dialed one number at a time and
checked four 512-byte echoes against the negotiated PPP peer.

| Number | Firmware carrier | Negotiated peer | Exact echoes |
| --- | --- | --- | --- |
| [7910](../artifacts/analog-sip-7910-v90-variants-20261129T032315Z/) | None. SIP 603, DTE `BUSY` | — | 0 sent |
| [7920](../artifacts/analog-sip-7920-v90-variants-20261129T032315Z/) | 52,000 V.90/LAPM | `10.254.114.1` | 4/4 |
| [7930](../artifacts/analog-sip-7930-v90-variants-20261129T032315Z/) | 52,000 V.90/LAPM | `10.254.116.1` | 4/4 |
| [7940, A-law RTP](../artifacts/analog-sip-7940-v90-variants-20261129T072525Z/) | None. DTE `NO CARRIER` | — | 0 sent |
| [7940, μ-law RTP](../artifacts/analog-sip-7940-v90-pcmu-20261129T073441Z/) | 50,666 V.90/LAPM | `10.254.118.1` | 0/1 before timeout |
| [7940, μ-law RTP at normal gain](../artifacts/analog-sip-7940-v90-pcmu-normal-20261129T073657Z/) | 44,000 V.90/LAPM | `10.254.118.1` | 0/1 before timeout |
| [7940, tighter receive servicing](../artifacts/analog-sip-7940-v90-tight-data-20261129T074134Z/) | 50,666 V.90/LAPM | — | 0 sent. LCP timed out |
| [7940, 320-byte control](../artifacts/analog-sip-7940-v90-short-echo-20261129T074134Z/) | 14,400 V.34/LAPM | `10.254.118.1` | 4/4 at 320 bytes |
| [7940, 320-byte control at normal gain](../artifacts/analog-sip-7940-v90-short-normal-20261129T074646Z/) | 52,000 V.90/LAPM | — | 0 sent. LCP timed out |
| [7940, normal gain with `&U1&N22`](../artifacts/analog-sip-7940-v90-rate-cap-20261129T093707Z/) | 34,666 V.90/LAPM | `10.254.118.1` | 4/4 at 512 bytes |
| [7950](../artifacts/analog-sip-7950-v90-variants-20261129T072525Z/) | 52,000 V.90/LAPM | `10.254.120.1` | 4/4 |

The 7910 PBX snapshots show the Cisco leg returning to Asterisk and
redialing the same number repeatedly. The caller received SIP 603 after
30 seconds. The packet capture has no RTP for that attempt.
The [alternate 7910 gateway trial](../artifacts/analog-sip-7910-v90-variant-alias-20261129T072942Z/)
used a temporary caller-ID-matched alias to send the same called number
via the A-law-only `toprouter-bri` endpoint. The call still returned
through `6501` and redialed 7910. The guard requested hangup on the
probe's own channel. The temporary alias was removed and the stock
7910 extension remained in place.
A [μ-law retry](../artifacts/analog-sip-7910-v90-pcmu-20261129T073657Z/)
on the stock 7910 route also returned through `6501`. The scoped guard
ended the probe, which reported `BUSY` without carrier or PPP.

7940 answered at SIP level. Both PBX legs negotiated A-law RTP, while
the peer's CRC-valid INFO0d advertised μ-law. The caller requested
V.90 and sent a valid CPt. The peer reached TRN2d, and the caller later
requested V.34 and returned `NO CARRIER` before PPP could start.

The μ-law trial reused the 10 ms timing and attenuation, using SIP
account 6000 to negotiate μ-law on both legs. It completed PAP and IPCP.
The peer journal records one 540-byte packet in each direction. The
[DTE capture](../artifacts/analog-sip-7940-v90-pcmu-20261129T073441Z/partial-echo-verification.json)
contains a matching echo header and the first 349 payload bytes exactly.
The last 163 payload bytes and closing PPP flag never reached DTE.
The captured caller waveform contains CRC-valid μ-law CPt and CP, and
the RTP receiver recorded no missing samples. The trace therefore
localizes the observed loss to the downstream data transfer after IPCP.
The normal-gain repeat reached the same physical `/dev/ttyds7` listener.
It reproduced the same cutoff at 383 serial octets after the opening
HDLC flag, including the same 349 exact payload bytes. Its peer journal
also recorded 540 bytes in each direction.

The tighter-servicing control retained the 4,096-instruction training
batch and reduced the data batch from 1,024 to 512 at receive-mode entry.
It established V.90 carrier. The transmitter recorded 1,022 RTP rebuffers,
and LCP timed out before PAP or any echo. The 512-instruction setting
was scoped to the test probe.

The shorter control returned four exact 320-byte echoes over
V.34/LAPM. Its normal-gain repeat reached V.90, but received no valid
LCP frames and sent no echo. The later same-call sweep below supplies
the short-versus-long V.90 comparison. The test container was stopped
and its CPU assignment restored after the final control.

On 7920, 7930 and 7950, the RTP captures contain valid CPt and CP and the
peer's TRN2d, with zero timestamp gaps. Raw DTE replay verified the four
payloads, both IPv4 endpoints and both checksums. The peer journals
independently show PAP, IPCP, and 2,160 IP bytes in each direction. Each
peer acknowledged the probe's LCP termination. The stock listeners
remained in place.

### 7940 payload sweep (2026-11-29)

Both trials used μ-law RTP, 10 ms line frames and low-latency buffering.
The probe queues each successive echo only after it receives the previous
reply. The planned payload lengths were 320, 340, 352 and 512 bytes.

| Trial | Firmware carrier | Exact payloads in sequence |
| --- | --- | --- |
| [Calibrated attenuation](../artifacts/analog-sip-7940-v90-sweep-calibrated-20261129T093220Z/) | `NO CARRIER` after V.90 then V.34 training requests | — |
| [Normal gain](../artifacts/analog-sip-7940-v90-sweep-normal-20261129T093220Z/) | 34,666 V.90/LAPM | 320, 340, 352, 512 bytes |

On the normal-gain call, original Courier 4.03 firmware completed direct
PAP and IPCP with peer `10.254.118.1`. Independent DTE replay checked
the four corresponding request/reply sequences, addresses, checksums
and every payload byte. The 352- and 512-byte replies exceeded the
previous 383-wire-octet cutoff. The peer acknowledged LCP termination.
The [answerer journal](../artifacts/analog-sip-7940-v90-sweep-normal-20261129T093220Z/answerer-journal.txt)
identifies `/dev/ttyds7` and records 1,636 IP bytes each way.
The run reported zero active receive underruns and 1,048 transmit
rebuffers. The result covers this bounded mixed-size sequence.

The [rate-limited repeat](../artifacts/analog-sip-7940-v90-rate-cap-20261129T093707Z/)
kept normal gain, μ-law, and low latency, and set `&U1&N22` using the
original firmware's `&N22` entry for 34,666 bit/s. It reached
`34666/ARQ/V90/LAPM`, completed PAP/IPCP, returned four exact 512-byte
echoes and acknowledged LCP termination. Independent replay of the
ordinary DTE streams verified all four, totaling 2,048 payload bytes in
each direction. The [peer journal](../artifacts/analog-sip-7940-v90-rate-cap-20261129T093707Z/answerer-journal.txt)
confirmed 2,160 IP bytes in each direction on `/dev/ttyds7`. The caller
reported zero active receive underruns and 13 transmit rebuffers. The
repeat qualifies the bounded exchange at this
profile. The earlier high-rate truncations remain separate observations.

The [automatic-rate LAPM trace](../artifacts/analog-sip-7940-v90-rate-trace-20261129T093707Z/)
connected at 48,000 V.90/LAPM and timed out during LCP. The passive
observer counted 62 receive CRC rejections. The
[bank capture](../artifacts/analog-sip-7940-v90-rate-trace-20261129T093707Z/bank-analysis.json)
recorded 50 full-status reads. Its separate signature-filtered trigger
froze on an attempted output of `0x37` with all six banks busy. The CPU acknowledgments around
that trigger were 974 guest instructions apart. This reproduces the
finite-bank failure at the 1,024-instruction data setting on this run.
RTP playout also recorded 160 missing samples, so the capture does
not isolate a single cause for every CRC rejection.

The [capped LAPM trace](../artifacts/analog-sip-7940-v90-cap-trace-20261129T094126Z/)
also reached 34,666 V.90/LAPM and completed PAP. IPCP timed out before
any echo. It had two receive CRC rejections and 20 valid received LAPM
I-frames, compared with 62 rejections and three valid I-frames on the
automatic-rate trace. Both traces recorded 160 missing RTP playout
samples and 13 transmit rebuffers. The capped trace had no signature-
filtered output-exhaustion trigger. Its raw full-status count includes
polls without a matching data publication and cannot be read as a
dropped-byte count. The two traces are a comparison of observed calls.
The data exchange pass is the separate uninstrumented capped run above.

The stock 7940 listener remained active. The batch restored the probe
container's CPU assignment and stopped it after the last call.

## Demonstrated defect

SIP run setup selects a 4096-instruction DSP scheduling batch to retain real-time training headroom. That also allowed the DSP to publish several XF edges and fill all six ASIC receive banks before the CPU could acknowledge any of them.

The CPU's 64-instruction IRQ recognition interval did not solve this: recognition cannot observe an edge until the DSP has actually run. Captured CPU bank reads clustered **exactly 4096 guest instructions apart**. At the captured 3,399,663 instructions/s this is approximately 1.205 ms. Even an instantaneous consumer can then drain at most about 4,980 byte-sized bank publications/s, below a 52,000-bit/s downstream's 6,500 bytes/s before considering control publications and burst alignment.

A matched live capture distinguishes this from a general inability to decode the downstream:

* Archive: `.artifact-archives/analog-sip-vmhost-v90-training-20261102-195908/`.
* Native pre-descrambler samples, independently descrambled with the standard [18,23] taps, contain a **CRC-valid 45-byte LAPM XID**; its FCS residue is `f0b8`.
* The simultaneously captured CPU-side bank stream does not preserve that complete frame.
* Earlier CPU CRC-gate observations likewise show truncated 33/34-byte XID-shaped frames rejected by the original firmware. Its computed CRC agrees with an independent calculation over the bytes actually received: the CRC check itself is not the defect.
* At the original coarse quantum, the full run reports 142,093 coalesced XF edges and 57,224 delivered frame interrupts. These are whole-run counters, not counts limited to a particular payload interval.

The original firmware output routine at `8320` explicitly returns without publishing when the selected bank is busy. Enlarging the six-bank device, accepting bad CRCs, or forcing carrier would hide this error, not repair it.

## Repair

The original resident's runtime command `000a` selects its receive byte/bit-framing routine. On this command, **ROM SIP bridges cap an oversized scheduling quantum at 1024 CPU instructions**:

* Smaller user-configured quanta remain unchanged.
* Other runtime commands, non-ROM paths, and non-SIP transports are unchanged.
* Reset restores the configured training quantum.
* Accumulated CPU ticks, DSP cycle debt, codec credits, and exchange credits are retained; no elapsed work is discarded or duplicated by the change.
* CPU/DSP frequencies, CPI, UART baud, the 64-instruction IRQ recognition interval, waveform buffering capacities, firmware, thresholds, and CRC handling are unchanged.
* Status now exposes configured/effective scheduling batches and a bounded change history.

This is a coupling-latency correction, not a clock-frequency adjustment. The coarse training path is retained deliberately: starting a whole live call at 128 instructions aborted on receive backlog, while a whole-call 1024-instruction control incurred 13,334 active receive-underrun samples and failed to connect. Neither is a valid clean PHY control or an adopted workaround. No reserve/capacity enlargement was used to conceal these failures.

## Positive live experiment

Archive: `.artifact-archives/analog-sip-vmhost-v90-training-20261102-201937/`.

The isolated experiment applies the same 4096→1024 transition on runtime `000a`, without changing firmware or device capacity. It transitions at CPU instruction 133,377,920. The call reports `CONNECT 50666/ARQ/V90/LAPM/V42BIS` and the readable menu. The answerer journal is archived as `7900-independent-peer-journal.txt`.

The run ends normally at its 300-million-instruction bound, approximately 88.44 seconds wall time. Active receive underruns: **0**; receive rebuffers: **0**; no receive-backlog error. The later DSP mode transitions include renegotiation/retrain sequences, so this is not evidence of a stable long-duration 50,666-bit/s payload link.

Earlier coarse-batch normal-mode calls genuinely established `52000/V90/NONE` and `40000/V90/NONE`, but their menus/echoes were corrupt. Lowering the requested rate alone did not fix the transport handoff; those are not usable-link qualifications.

## Regression evidence

`tests/test_sip_data_batch.py` covers the receive-mode guard, smaller explicit quanta, unrelated commands/transports, retention of clock credits, idempotence, reset-net restoration, and bounded diagnostics.

A component load test runs the **original resident output routine**, loaded from the 403 ROM, against the actual six-bank native device. It offers the captured 45-byte XID at 52 kbit/s, with an instantaneous CPU ACK on each serviced nominal XF event. This is an intentionally optimistic consumer, not a simulated successful call:

| Coupling quantum | Bytes preserved |
| --- | ---: |
| 256 | 45/45, exact |
| 1024 | 45/45, exact |
| 4096, uncapped negative control | 36/45 |

The test does not modify the resident routine, relax an FCS, or enlarge a queue. It demonstrates starvation even before real CPU ISR work is charged. It is not an exact physical-time or full-CPU replay.

Validation after this change:

* New regression file: **21 passed**, local and isolated Linux.
* Local focused SIP/native-port/XF/delayed-call/serial/phase-2-analysis selection: **166 passed**, using the existing sibling NumPy environment on `PYTHONPATH`.
* Isolated Linux SIP-data/quiet-clock/serial/native-port/XF selection: **89 passed**.
* A separate broader bridge selection encountered the previously known, unrelated `test_audio_line_frames_are_paced_at_codec_rate` fixture error: its incomplete `__new__` bridge lacks `line`. That selection was **71 passed, 1 failed**; it is not represented as a clean full-suite run.

## 7910: correct the transport-law assumption before another control

The earlier PCMU/account-6000 7910 normal-mode call (`20261102-194002`) fell back to `31200/V34/NONE`; the first attempt using PCMU with account 2905 was rejected with SIP 488 and never trained.

Further offline inspection of the answered PCMU recording shows:

* CRC-valid digital **INFO0d advertises A-law**: body bit 27 is 1. `tools/analyze_v34_phase2.py` now exposes this as `pcm_law`, with recorded-frame and bit-position regressions. This supersedes treating the previous endpoint/controller mapping as sufficient evidence that this particular call's digital modem is μ-law.
* Its downstream includes ±8 zero slots and ±3900 TRN1d levels in the PCMU recording. These map back to the A-law zero slots and U_INFO 78 levels.
* Reversing the recording's μ-law companding into A-law for **offline analysis only** allows the independent, strict A-law phase-3 decoder to recover Sd (64 repetitions), S-bar-d (8), and **52 CRC-valid Jd frames**, including J'd and entry into DIL.
* A separate diagnostic μ-law analysis with nonzero-zero-slot tolerances also recovers those Jd frames. Neither analysis changes the emulator, firmware, or live acceptance criteria.
* The decoder's DIL preset is not the actual Courier Ja descriptor, so its later DIL coverage/usable-level statistics are **not** a conformance grade for this call.

The next live 7910 control should therefore use the already available **2905/PCMA** path, verify both negotiated PBX legs, and retain the repaired data-phase coupling. No PBX, modem, authentication, or peer configuration needs changing for that control. Until a real live result exists, neither V.90 carrier nor V.90 PPP on 7910 is claimed.

## Two-call 7910 capacity check (2026-11-03)

The answerer configuration lists `/dev/ttyds3` and `/dev/ttyds4` on controller 1, both answering **7910**. The previous launcher treated any activity on gateway 6501 as busy; that was unnecessarily restrictive. The revised launcher counts actual caller-side 7910 dialogs and permits a second call, while still preventing overlapping use of our own test account. It issues no channel-clear or peer-reconfiguration command.

In `20261103-053043`, Asterisk simultaneously recorded the existing 6314→7910 dialog (`00001676/00001677`) and the new 2905→7910 dialog (`00001678/00001679`). The new call connected at **31200/ARQ/V34/LAPM/V42BIS**, received PPP LCP requests, and ended at its normal bound. The original dialog was still Up in the postflight snapshot. This verifies concurrent call admission and a second modem connection on the **same number**; a new number is not needed for that capacity check. It does not prove which physical tty accepted either call.

A subsequent PPP-oriented repeat (`20261103-053319`) was answered at SIP level but returned **NO CARRIER** before PPP began. This was not a BUSY/capacity rejection, and no PPP authentication or payload success is claimed for it. By final postflight no channels remained active. No unrelated call was explicitly cleared.

## Next qualification

1. Recheck per-number capacity, allowing two 7910 calls; preserve unrelated sessions.
2. Qualify normal-gain 7900 V.90 with the same bounded direct PPP exchange.
3. Trace why the Cisco leg returns 7910 to Asterisk before repeating its modem qualification.
4. Characterize retrains, sustained duplex throughput, and the stock PTY/kernel-pppd path separately. The earlier [7910 PPP qualification](analog-sip-7910-ppp-20261102.md) remains V.34 evidence.
