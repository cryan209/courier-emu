from __future__ import annotations

# Observed Courier boards use a TMS320C51; MICA uses a C53.
# Board wiring and firmware layout do not identify the DSP model. The older
# C50 inference was superseded by the probes in docs/board-parts.md.

from collections import Counter, deque
from dataclasses import dataclass, field
import json
import math
import os
from hashlib import sha256
from pathlib import Path
from typing import Any

from .codec import CodecBringUp
from .daa import CourierDaa, DAA_FRAME_SAMPLES, DAA_SAMPLE_RATE, RingSource
from . import asic
from . import boot_rom
from .dsp import NativeC5x
from .ata import SipLine
from .exchange import DtmfDecoder, LineExchange
from .line import (
    CALL_ANSWERED,
    CALL_CLEARED,
    CALL_IDLE,
    CALL_RINGING,
    CALL_SEIZED,
    CALL_STATE_NAMES,
    LINE_FRAME_INSTRUCTIONS,
    LINE_FRAME_SAMPLES,
    LineFrame,
    LineLink,
)
from .timebase import DEFAULT_COURIER, Timebase
from .resample import BandLimitedResampler
from .sip import PolyphaseResampler, SipSession
from .xmf import XmfImage


DSP_COMMAND_PORT = 0x1E

DSP_WINDOW_FIRST = 0x40
DSP_WINDOW_LAST = 0x4E
DSP_WINDOW_STRIDE = 2
# The downloaded low bank contains the C50 TDM transmit ISR at 0x0228. Its
# branch vector itself is in unavailable customer mask ROM; match the ISR's
# opening words before supplying that one recovered vector.
# The rate at which this harness carries the analog line: the DAA, the
# exchange and the peer link all speak it. The line itself has no sample rate,
# so this is a representation, not a measurement - which is exactly why it must
# not leak into the DSP. See docs/ac01-codec-protocol.md.
LINE_RATE = DAA_SAMPLE_RATE
# C50 instructions per 80186 instruction: the clock ratio times the 80186's
# cycles per instruction, because the C50 is single-cycle and the 186 is not.
#
# The clock ratio is **one**. The old comment here said "20 MHz 80186 / 25 MHz
# C52" - quoted verbatim, so it keeps the old part name; see the note at the
# top of this module - but 25.8048 MHz is `main211`'s crystal, not this board's: the 302/403
# unit is 20.16 MHz throughout - its boot ROM, its DAA notes and its timer
# programming all say so - and both processors run from it. What was left was
# the 5:4 applied to an instruction count, which is wrong twice over.
# The clock ratio is one **on the 302/403**, where both processors run from
# the 40.320 MHz can. It is not one on the 2806: `docs/asic-pinout.md` traces
# the C5x's CLKIN to the ASIC, which runs from that same can on either board,
# so the 2806's 25.8048 MHz crystal is the CPU's alone and the DSP does not
# speed up with it. Two boards that share a cycles-per-instruction therefore
# do not share this ratio - 5.93 against 4.63 - which is why it is asked of
# the board rather than written out here.
DSP_CLOCK_RATIO = 1
DSP_CYCLES_PER_X86 = DEFAULT_COURIER.dsp_cycles_per_x86


class Resampler(BandLimitedResampler):
    """Streaming conversion between the line's rate and the codec's.

    The AC01's conversion rate is its own, from the A and B registers off MCLK,
    and the firmware retunes B at runtime for each V.34 symbol rate - 7200,
    7578.95 or 8000 Hz, and 9600 Hz in a call. Carrying audio across that
    boundary at a fixed rate makes every frequency wrong by the ratio, in
    whichever direction it is neglected.

    It is band-limited because the line between the exchange codec and the
    AC01 is. This used to interpolate linearly, which carried a band-limited
    signal from 8 kHz to 9600 Hz at 9.4 dB SNR across 300-3800 Hz - 25 dB at
    1 kHz, 5.5 dB at 3.3 kHz - on every call, in both directions. The x2
    client's rate chooser measured a channel too poor for any PCM rate. See
    courier_emu/resample.py.
    """


class LineToCodec(Resampler):
    """The line -> codec direction, whose input rate is the harness's own."""

    def __init__(self, input_rate: int = LINE_RATE) -> None:
        super().__init__()
        self.fixed_input = float(input_rate)

    def convert(self, samples: list[int], output_rate: float) -> list[int]:
        return super().convert(samples, self.fixed_input, output_rate)


# Not confirmed against an IMR. The 2.1.1 resident's own init writes IMR =
# 0x002a at 0x80cb, which leaves bit 7 (TXNT) masked, so nothing dispatched
# here can be taken; what actually services the frame on that build is the
# primary port's XINT, which the core now latches on the same edge whatever
# line a caller names. Treat this number as the vector this path installs,
# not as evidence about the board.
C50_TDM_IRQ = 7
# A word offset into the resident segment, not an absolute program address:
# the 2.1/2.2 resident loads at 8000, so the handler is at 8228.
C50_TDM_ISR = 0x0228
C50_TDM_ISR_SIGNATURE = bytes.fromhex("ffbd5208b0bf030090bf")
# Call overlay 7 is stored at b9c0 with branches already linked for c418. The
# ASIC publishes that bank over c418..ce6f when it starts the datapump.
C50_CALL_OVERLAY_SOURCE = 0xB9C0
C50_CALL_OVERLAY_DESTINATION = 0xC418
C50_CALL_OVERLAY_WORDS = C50_CALL_OVERLAY_DESTINATION - C50_CALL_OVERLAY_SOURCE
# The overlay is linked independently in each supervisor build.  Its first
# instruction pair is stable, while the following branch displacement changes
# between firmware revisions.
C50_CALL_OVERLAY_SIGNATURE = bytes.fromhex("4a6908e3")
# The signature alone does not identify a *stored* overlay. 302 and 403 carry
# the same dispatcher as live resident code at its own address, and an earlier
# revision published 2,537 words of it over c418..ce00 with every internal
# branch still pointing back at the original. A stored copy is pre-linked for
# the destination, so its first branch target is the one word that tells the
# two apart: 2.1/2.2's c419 reads `bcnd c425`, and a self-linked copy at ba2f
# reads `bcnd ba3c`. See docs/v8-call-overlay-misplacement.md.
C50_CALL_OVERLAY_BRANCH = 0x0D
# 80186 ports, the tag pair then the word pair.
DSP_RUNTIME_PORTS = asic.cpu_ports("tag") + asic.cpu_ports("word")

# A supervisor sends the C50 program through one of two transfer protocols,
# and they are not compatible enough to merge. An update payload's supervisor
# strobes eight bytes at a time from one window on port 0x1e. A flash ROM's
# downloader at e47b alternates two windows, strobing 0x40..0x4e with 1 and
# 0x50..0x5e with 2, both on port 0x18, and finishes by submitting its word
# checksum with 4.
#
# The collision that forces a profile rather than a union: 0x58..0x5e are the
# runtime mailbox registers in both protocols, but in the ROM's they are also
# the upper half of the second transfer window. Nothing in a single write
# distinguishes the two uses, so the download's own completion does - before
# the program is in, those ports are window lanes; after it, they are the
# mailbox. That is the order the hardware runs them in.
ROM_COMMAND_PORT = 0x18
ROM_CHECKSUM_STROBE = 4

# Once the resident runs, the same window is six data lanes each way, one word
# per bank: CPU ports 0x40+4i (low) and 0x42+4i (high) are the C5x's PA 0x58+i.
# The resident walks them with AR6 circular over 0x58..0x5d (CBSR2/CBER2 at
# 8038) and keeps its handshake in PA6: bit i is a CPU word waiting in bank i,
# which 82c1 takes; bit 8+i is room for a word to the CPU, which 8320 fills.
# It writes each bit back to clear it. The CPU commits a bank with
# `out 0x18, bit` and acknowledges one with `out 0x1a, bit`, and reads both
# ports as the opposite sense - bank free, word waiting - above a constant
# 0xc0 (the board reads c0/c6/c7 under &T8, ff idle; docs/asic-port-map.md).
LANE_BANKS = 6
# Codec samples the receive queue must hold when a frame of line audio
# arrives. Only a margin against the few samples by which delivery and
# consumption wobble (it holds 30-34 through a call): a whole frame, 100 ms
# each way, put enough delay on a 403 pair that it stopped training at all.
# See _queue_line_audio.
RX_CUSHION_SAMPLES = 32
# Codec samples to accumulate, and the most service chunks to wait for them,
# before the line exchange runs (see _service_line).
LINE_SERVICE_MIN_SAMPLES = 16
LINE_SERVICE_MAX_SKIP = 8
LANE_RX_ACK_PORT = 0x1A
LANE_FIRST_PORT = 0x40
LANE_DSP_FIRST = 0x58
LANE_DSP_STATUS = 0x56
LANE_MASK = (1 << LANE_BANKS) - 1
# The value e3aa writes to 0x1c as it leaves, on both its paths.
ENTRY_REQUEST_COMPLETE = 2


@dataclass(frozen=True)
class TransferProfile:
    """How a supervisor moves program words into the DSP."""

    name: str
    command_port: int
    # Strobe value to the base port of the window it commits.
    windows: tuple[tuple[int, int], ...]
    checksum_strobe: int | None
    # Whether the runtime mailbox registers double as transfer window lanes.
    mailbox_shares_window: bool

    @property
    def first_strobe(self) -> int:
        return self.windows[0][0]

    def lanes(self) -> dict[int, tuple[int, int]]:
        """Map each window port to the strobe that commits it and its lane."""
        return {
            base + lane * DSP_WINDOW_STRIDE: (strobe, lane)
            for strobe, base in self.windows
            for lane in range(8)
        }


XMF_TRANSFER = TransferProfile(
    "xmf", DSP_COMMAND_PORT, ((1, DSP_WINDOW_FIRST),), None, False
)
ROM_TRANSFER = TransferProfile(
    "rom", ROM_COMMAND_PORT, ((1, 0x40), (2, 0x50)), ROM_CHECKSUM_STROBE, True
)

# The supervisor's receive table stores this tag's data word at [0x287], which
# is the DAA revision `ATI7` prints and which the product ID at 0x8369d
# branches on. Its three neighbours -- 0x7c, 0x7d, 0x7e -- fill [0x283]/[0x285],
# [0x27f] and [0x281] from the same handler and are still unidentified.
DAA_IDENTITY_TAG = 0x7B

# The line-detector poll the supervisor's countdown chain runs, and the tag
# its reply comes back under. One state of the chain armed at 0x5db6c writes
# 0x7c00 to the board and the state after it consumes the answer, which the
# receive handler stores at [0x285]/[0x283]. That word is banded
# zero / 1..0x60 / above 0x60, and the low band is what increments the
# five-hit detector byte at [0x649]. The request carries the same tag back.
DETECTOR_TAG = 0x7C
# Any reading inside the low band does the same thing; the middle of it is
# chosen so neither boundary is being relied on.
DETECTOR_PRESENT_LEVEL = 0x30

# The DSP's own half of the mailbox, read out of the resident bank rather than
# inferred from port traffic (docs/who-produces-the-events.md). Its dispatcher
# at program 0x8387 polls bit 15 of the status latch, takes the tag from cell
# 0x5e and the word from 0x5f, acknowledges with bit 0, rejects tags above
# 0x7f, and vectors through a 128-entry table at program 0x83e9. `lamm`/`samm`
# mask the address to 0x7f, so these are plain data cells 0x0057/0x005e/0x005f.
HOST_STATUS_CELL = asic.dsp_register("status")
# The ASIC's doorbell into the DSP, measured: ASIC pin 109 goes to DSP pin 39,
# which is INT2 (docs/asic-pinout.md). It is also the only external interrupt
# any resident arms - IMR = 0x002a is INT2, TINT and XINT - and the resident's
# INT2 handler is a bare `rete` at 0x819d, reached through the mask ROM's
# dispatch cell @61. A handler that does nothing is the whole point: the part
# sleeps in the IDLE at 0x80fa, the pin ends the IDLE, and the poll of PA7 on
# the way back round is what actually finds the work. See
# docs/dsp-cpu-interconnect.md.
DSP_HOST_DOORBELL_IRQ = 1
# The C51's 8K of on-chip mask ROM occupies program 0000..1fff; its SARAM
# starts at 2000 (courier_emu/dsp_probe, measured on the 2806 board). A group
# the loader writes below this reaches ROM space and never reads back.
C51_MASK_ROM_WORDS = 0x2000
# The mask ROM's download loop, from the first `bit @56` to the last word
# that acknowledges a group. Only inside this span is the C51 listening to
# the ASIC's command register.
C51_ROM_LOADER_LOOP = range(0x0638, 0x0653)
# The data cell the mask ROM's NMI vector dispatches through - `lamm @6a`
# at program 0x0024 - and the entry its own startup puts there, which is the
# parallel loader at 0x0610. See `_settle_nmi_dispatch`.
C51_NMI_DISPATCH_CELL = 0x006A
C51_ROM_NMI_ENTRY = 0x0610
HOST_TAG_CELL = asic.dsp_register("tag")
HOST_WORD_CELL = asic.dsp_register("word")
# `BIT dma, code` on the C5x tests bit (15 - code), not bit `code`. The
# dispatcher's poll is `4f7d`, which disassembles as `bit 15, @7d` and tests
# **bit 0**, so the pending flag the ASIC raises is bit 0 and not bit 15.
HOST_MESSAGE_PENDING = 0x0001
# The two builds reach these three registers by different routes. 3.1.2 loads
# a short immediate - `b157` is `lar ar1, #57` in one word - and reads through
# `lamm`, which masks the address to 0x7f. 3.0.13 loads a long immediate -
# `bf09 ff57` - and reads the full address through its own helper. Since
# 0xff57 & 0x7f is 0x57 these are one register on the part, seen through the
# MMR window and through the 0xff00 mirror. A flat model has two locations, so
# every access has to land on both or the halves cannot see each other - 3.0.13
# even acknowledges with `samm @57`, masked to 0x57, having read 0xff57.
HOST_MIRROR = 0xFF00

# The return leg. The DSP's message sender at 0x83d6 puts the queued word on
# its own port 0x5e and the second half on 0x5f, then completes with
# `lacl #02 ; samm @57`; the stream sender at 0x849e writes port 0x60 and
# raises `#04`. The CPU sees those two as 0x1c bits 1 and 2, and reads the
# tag from 0x58/0x5a, the word from 0x5c/0x5e and the stream from 0x60/0x62.
DSP_SEND_COMPLETE = 0x02
DSP_STREAM_READY = 0x04
# The resume poll at DSP 0x8462 tests *bit 13* of the status latch, not the
# absence of bit 2: `bit 13, @7d / retc ntc`, then it reads the vector the
# tag-06 handler armed at cell 0x039e and `bacc`s into the coroutine. So the
# CPU's acknowledgement has to raise bit 13 - one word per acknowledgement.
# and by the same inversion `bit 13, @7d` (`4d7d`) tests **bit 2**.
DSP_STREAM_RESUME = 0x0004

# A ROM build's frame interrupt, and the firmware says which one. The 403 and
# 302 residents write IMR exactly once - `samm @04` appears once in each, at
# 0x809e, with 0x002a - enabling INT2, TINT and XINT. RINT (bit 4) is never
# enabled, and a cold start leaves the mask ROM's XINT dispatch cell @65
# holding the resident's own handler at 0x8178 while @64, RINT's, still holds
# the unused stub. So the frame service runs on the *transmit* interrupt: 5.
# That agrees with the ISR that zeroes @6b, the cell the idle wait at 0x813b
# spins on. The slot is (irq + 1) * 2 from the vector base, so 0x0c above the
# bank's entry word.
#
# This replaces an empirical reading - "4 and 6 leave it in idle and 5 takes
# it out" - which reached the same number without saying why, and which read
# the interrupt as the receiver's.
C50_ROM_FRAME_IRQ = 5
C50_ROM_FRAME_VECTOR = 0x0C
# These are C52 register addresses, not 80186 ports. `asic.py` holds the one
# table that says which CPU port reaches which of them; take them from it so
# the two numberings cannot drift apart. CPU 0x5e is the high byte of the
# *word*; DSP 0x5e is the *tag*.
DSP_TAG_PORT = asic.dsp_register("tag")
DSP_WORD_PORT = asic.dsp_register("word")
DSP_STREAM_PORT = asic.dsp_register("stream")
# The ASIC does not decode the DSP's whole port number. Measured on the board
# (artifacts/dsp-port-fold-01): A0-A3 and A5 reach the gate array and A4 does
# not, so ports differing only in bit 4 are one register to it - a mailbox
# frame sent to 0x4e/0x4f arrives exactly as one sent to 0x5e/0x5f, and one
# sent to 0x6e/0x6f does not arrive at all.
#
# Bits 6 and 7 were NOT measured. Masking with 0x2f therefore models the decode
# as narrower than it may be: it will accept 0x0e or 0x8e as the tag port,
# which the board might well reject. That is the known limit of this constant.
ASIC_DSP_PORT_MASK = 0x2F



def _peak(samples) -> int:
    """The largest magnitude among integer samples, 0 for none: max(abs(s))."""
    return max(max(samples), -min(samples)) if samples else 0

def asic_decodes(port: int, canonical: int) -> bool:
    "Does the ASIC see `port` as `canonical`? See ASIC_DSP_PORT_MASK."
    return (port & ASIC_DSP_PORT_MASK) == (canonical & ASIC_DSP_PORT_MASK)

# How the supervisor's dialer asks for a tone. `0x6353c` folds a dial-string
# character down to its keypad index and sends it as this tag; the encoder
# emits `0x1600` first and again when the tone ends, so a digit is exactly a
# `0x13` between two `0x1600`s. Both tags are also register lanes in the
# call-start block, which is why the preceding message decides.
DIAL_TONE_TAG = 0x13
DIAL_SILENCE = (0x16, 0x0000)
# The keypad index the supervisor sends, decoded from its own encoder at
# 0x6353c: characters below '*' gain 6 and characters below '0' gain 0x11, so
# '#' lands on 0x0a and '*' on 0x0b; 'A'-'D' lose 5 to land on 0x0c-0x0f; and
# '0'-'9' pass through, leaving the low nibble equal to the digit. It is one
# nibble, because the encoder masks it to one before it sends.
DIAL_TONE_DIGITS = "0123456789#*ABCD"


@dataclass
class BridgeStatus:
    active: bool
    launched: bool
    boot_rom_enabled: bool
    bootstrap_bytes: int
    bootstrap_match: bool | None
    bootstraps: int
    overlay_downloads: int
    line_service: dict[str, int]
    overlay_words_verified: int
    overlay_words_unreadable: int
    overlay_id: int | None
    overlay_match: bool | None
    overlay_heads: list[str]
    overlay_destinations: list[str]
    overlay_destination_waits: int
    transfer_commands: int
    mailbox_commands: int
    mailbox_windows: dict[str, int]
    runtime_messages: list[str]
    runtime_message_counts: dict[str, int]
    runtime_inbound_delivered: dict[str, int]
    runtime_message_first_seen: dict[str, int]
    runtime_message_first_pc: dict[str, str]
    runtime_words_queued: int
    detector_replies: int
    host_messages_delivered: int
    dsp_messages_taken: int
    dsp_stream_acks: int
    rx_acquisition_assist_enabled: bool
    rx_acquisition_assisted: bool
    error: str | None
    dsp: dict[str, int | bool]
    dsp_host_ports: dict[str, dict[str, int]]
    dsp_memory_map: dict[str, int | bool]
    asic: dict[str, Any]
    serial_port: dict[str, int]
    v8_io_events: list[dict[str, int | bool]]
    dsp_pc_trace: list[dict[str, int]]
    dsp_data_events: list[dict[str, int]]
    dial_digits: str
    daa: dict[str, str | int | bool] | None
    sip: dict[str, str | int | bool | list[str]] | None
    line: dict[str, Any] | None = None
    codec: dict[str, Any] | None = None
    exchange: dict[str, Any] | None = None
    # The native core's own codec and frame-driver state. This is where "the
    # queue is fed but nothing is consumed" has to be answered, and nothing
    # else reported it.
    core_codec: dict[str, Any] | None = None
    # Each change of the AC01's registers, sampled once per line frame: the
    # gains in register 4 and the rate in 1-2 move during a call, and the
    # final snapshot above cannot say when.
    codec_register_history: list[dict[str, Any]] = field(default_factory=list)
    line_rx_peak: int = 0
    codec_queue_peak: int = 0
    codec_in_peak: int = 0
    codec_handed_ever: int = 0
    codec_handed_peak: int = 0
    codec_handed_at: int = 0
    core_rebuilt_at: int = 0
    # Overlay half-block strobes the x86 engine's port model served natively.
    overlay_strobes_native: int = 0
    # Boot-download strobes it served natively.
    boot_strobes_native: int = 0
    codec_replayed: int = 0
    # Messages the resident originated, as opposed to the ones the bridge
    # synthesises for it at call-overlay activation.
    dsp_originated_messages: int = 0
    dsp_originated_tags: dict[str, int] | None = None
    # Every message the DSP actually sent, decoded from the port writes as
    # they happened rather than sampled. `dsp_originated_tags` is a poll and
    # tears message boundaries; this is the ordered truth.
    dsp_mailbox_log: list[dict[str, Any]] | None = None
    # Writes to the C52's MMR space. 0x00-0x35 are the part's own registers,
    # 0x50-0x5f the ASIC window, and 0x36-0x4f a gap answered from storage.
    dsp_mmr_writes: dict[str, int] | None = None
    dsp_cells: dict[str, str] | None = None
    dsp_writes: list[dict[str, int]] | None = None
    native_mailbox_services: int = 0
    configured_scheduling_batch: int = 256
    scheduling_batch: int = 256
    scheduling_batch_changes: list[dict[str, Any]] = field(default_factory=list)


class CourierDspBridge:
    """Courier host-port window plus a batched 80186/C50 clock scheduler."""

    # See __init__; class-level so a bridge built without it has neither.
    _native_overlay = None
    overlay_strobes_native = 0
    _native_boot = None
    boot_strobes_native = 0

    def __init__(
        self,
        image: XmfImage,
        *,
        batch: int = 256,
        rx_samples: list[int] | None = None,
        daa: CourierDaa | None = None,
        sip: SipSession | None = None,
        line: LineLink | None = None,
        codec: CodecBringUp | None = None,
        ring: RingSource | None = None,
        exchange: LineExchange | None = None,
        dsp_trace_range: tuple[int, int] | None = None,
        dsp_peek: dict[int, str] | None = None,
        dsp_write_watch: int | None = None,
        trace_rom_link_errors: bool = False,
        rx_acquisition_assist: bool = False,
        legacy_carrier_fallback: bool = False,
        auto_answer: bool = True,
    ) -> None:
        self.image = image
        self.rx_acquisition_assist = rx_acquisition_assist
        self.expected_bootstrap = image.dsp_program_segments()[0][1]
        # A ROM locates its payload through its own download call site, which
        # an update payload has no need of; that is what tells the two
        # transfer protocols apart here.
        self.transfer = (
            ROM_TRANSFER if hasattr(image, "dsp_download") else XMF_TRANSFER
        )
        if self.transfer is ROM_TRANSFER:
            # A ROM's supervisor makes one download call covering the whole
            # payload, so the transfer is complete only once all of it has
            # arrived. There is no shorter resident bootstrap to recognize.
            self.bootstrap_target_size = len(self.expected_bootstrap)
        else:
            # The resident row of the supervisor's own overlay table gives the
            # length it transfers, which differs by family: 0xebb4 bytes on
            # 2.1/2.2, 0xcbc0 on 2.3. Neither is a container constant.
            self.bootstrap_target_size = len(self.expected_bootstrap)
        # Whether the part maps its on-chip ROM is a property of the silicon,
        # read from the resident's own PMST prologue: the B series leaves MP/MC
        # at the pin and runs with the ROM's vector table at 0x0000, the C
        # series forces MP/MC high and carries its own table at 0x1800. This
        # used to be an allowlist of bootstrap hashes, which had to grow for
        # every firmware revision of a board whose silicon never changed, and
        # which silently withheld the ROM from images that need it.
        #
        # The dump itself is from the 20.16 MHz board. Its low half is
        # byte-identical to the 25 MHz 2806 board's, which is the evidence that
        # it is mask ROM; the upper half has not been compared across parts.
        from .mailbox_compare import program as _program_words
        resident_origin = self.image.dsp_program_segments()[0][0]
        self.is3453 = resident_origin == 0x1000 and boot_rom.pmst_setting(
            _program_words(self.image), resident_origin) == 0x18b8
        self.board3453 = None
        self.maps_onchip_rom = boot_rom.maps_onchip_rom(
            _program_words(self.image), resident_origin
        )
        # Mapping the part's interrupt ROM does not imply that the CPU uses
        # the ROM resident-download protocol. XMF's single-window transport
        # retains its preloaded-resident model; only the two-window ROM
        # transport (or Board3453) drives the mask-ROM service loader.
        self.boot_rom_enabled = self.is3453 or (
            self.maps_onchip_rom and self.transfer is ROM_TRANSFER
        )
        self.core = NativeC5x(image, model="c52" if self.is3453 else "c51")
        self._configure_boot_rom()
        self._configure_frame_interrupt()
        self._reset_asserted = True
        self._loader_started = False
        self._loader_nmi_seen = False
        self._download_destination = image.dsp_program_segments()[0][0]
        self._dsp_trace_range = dsp_trace_range
        self.dsp_peek = dict(dsp_peek or {})
        self.dsp_write_watch = dsp_write_watch
        self.trace_rom_link_errors = trace_rom_link_errors
        self.rate_bit_source = {'1': 'tx', 'queue': 'tx_queue', 'dequeue': 'tx_dequeue',
                                'symbol': 'tx_symbol', 'symbol-ring': 'tx_symbol_ring',
                                'shaper': 'tx_shaper', 'mixer': 'tx_mixer'}.get(
            os.environ.get('COURIER_403_RATE_TX_TRACE'), 'rx')
        self._arm_core_traces()
        self._call_overlay = self._find_call_overlay()
        self._call_overlay_active = False
        # Aim the core's V.8 dispatcher counter at this image's own copies.
        # The default is 2.1/2.2's c418, which on a flash ROM names unrelated
        # resident code. See docs/v8-call-overlay-misplacement.md.
        self._v8_dispatch_pcs = self._v8_dispatch_addresses()
        if self._v8_dispatch_pcs and hasattr(self.core, "set_v8_dispatch_pcs"):
            self.core.set_v8_dispatch_pcs(self._v8_dispatch_pcs)
        self._call_resume_pending = False
        self._call_resume_state: dict[str, int | bool] | None = None
        self.batch = batch
        self._configured_batch = batch
        self._scheduling_batch_changes: list[dict[str, Any]] = []
        self._lanes = self.transfer.lanes()
        self._windows = {
            strobe: bytearray(b"\xff" * 8) for strobe, _ in self.transfer.windows
        }
        # The first window keeps the old name; the bootstrap recognition and
        # the status report both read it.
        self.window = self._windows[self.transfer.first_strobe]
        self.checksum_submits = 0
        # The C50 program word the supervisor asks the boot ROM to enter.
        self.entry_word = image.dsp_program_segments()[0][0]
        self.launched = False
        self._last_state: dict[str, int | bool] | None = None
        self._last_status: Any = None
        self._last_snapshots: dict[str, Any] = {}
        self.bootstrap = bytearray()
        self.active = False
        self.bootstrap_match: bool | None = None
        self._last_bootstrap_bytes = 0
        self._last_bootstrap_match: bool | None = None
        self.bootstraps = 0
        # A mid-call overlay transfer, which is a second download into a core
        # that is already running. Identified by content against the ROM's own
        # overlay table rather than by any value the bridge chooses.
        self._overlay_target = None
        self._overlay_buffer = bytearray()
        #: (destination, four words) for each group the resident has taken, in
        #: the order it took them. A payload is not one block at its entry
        #: word: the supervisor re-points ff62 between sections, so where each
        #: group landed is the only way to read the overlay back.
        self._overlay_groups: list[tuple[int, bytes]] = []
        self.overlay_words_verified = 0
        self.overlay_words_unreadable = 0
        self.overlay_downloads = 0
        # Why a side ships fewer line frames than its codec produced. The
        # originate early return below is the only originate/answer asymmetry
        # in _service_line, and a 69%/99% split between the two ends is what
        # put it under suspicion. See docs/v8-call-overlay-misplacement.md.
        # Budget the run on line frames, not x86 instructions. Two instances
        # given the same instruction budget stop at different points in call
        # time - measured at 22.82 s against 15.89 s on a 403 pair, a 44%
        # divergence - and the shorter-lived end silently truncates the call
        # for both. See docs/v8-call-overlay-misplacement.md.
        self.line_frame_budget: int | None = None
        self.on_line_frame_budget = None
        self._line_service = {
            "calls": 0,
            "no_codec_clock": 0,
            "originate_return": 0,
            "fallback_frames": 0,
            "drained_frames": 0,
            "buffer_left": 0,
            "budget_frames": 0,
            "tx_peak_codec": 0,
            "tx_consumed": 0,
            "ring_frames": 0,
            "peer_ring_frames": 0,
            "peer_ring_bursts": 0,
            "cut_through_at": -1,
            "call_state": CALL_STATE_NAMES[CALL_IDLE],
            "peer_ring_runs": [],
            "tx_index": 0,
            "tx_peak_line": 0,
        }
        # `out 0x1e, 4` at 0x8e631 starts an overlay transfer.
        self.transfer_start_command = 4
        self.overlay_id: int | None = None
        self.overlay_heads: list[str] = []
        self.overlay_match: bool | None = None
        self._t1_requested = False
        self._rx_acquisition_assisted = False
        self._overlay_status = 0x07
        # Bit 2 of port 0x1e is the C51 overlay loader's idle/ready bit, and
        # the supervisor polls it after the start strobe to learn that the
        # loader has latched its program pointer from ff62. True while that
        # latch is still outstanding.
        self._hybrid_return_applied: int | None = None
        self._overlay_destination_pending = False
        # ff62 as it stood when the start strobe arrived. The loader advances
        # it through a transfer, so after the first one it is never zero and
        # "nonzero" would pass instantly for every overlay after it.
        self._overlay_destination_mark = 0
        self._overlay_destination_write_mark = 0
        # Half-block strobes taken since the last `4` on the overlay port.
        # The loader spends the same value on both ends of a transfer, so
        # this is what tells the two apart. See the write path.
        self._overlay_halves_since_start = 0
        # The x86 engine's native port model, when it serves the overlay's
        # half-block strobes itself (LaneHostIo.serve_strobe). What it did is
        # replayed here by `_drain_native_overlay` before anything reads it.
        self._native_overlay = None
        self.overlay_strobes_native = 0
        self.overlay_destination_waits = 0
        self.overlay_destinations: list[str] = []
        self.transfer_commands = 0
        self.mailbox_commands = 0
        self.mailbox_windows: Counter[str] = Counter()
        self.runtime_messages: deque[str] = deque(maxlen=64)
        self.runtime_message_counts: Counter[str] = Counter()
        self.runtime_message_first_seen: dict[str, int] = {}
        self.runtime_message_first_pc: dict[str, str] = {}
        self.runtime_words_queued = 0
        self.asic_registers: dict[int, int] = {}
        self.asic_writes: Counter[int] = Counter()
        self._asic_call_engine_started = False
        self._asic_commit_edges = 0
        self._asic_dsp_register_commits = 0
        self._v8_armed = False
        self.detector_replies = 0
        self.host_messages_delivered = 0
        self.dsp_messages_taken = 0
        self.dsp_stream_acks = 0
        self._runtime_mode = False
        self._runtime_ready = False
        self._runtime_ready_delay = 0
        self._runtime_header = 0xFFFF
        self._runtime_data = 0xFFFF
        # The message the supervisor has finished assembling, waiting for its
        # commit. Delivering the latch instead of this pair handed the DSP a
        # new tag with the previous message's data whenever a 0x1c bit 0
        # landed between the tag writes and the data writes.
        self._runtime_pending: tuple[int, int] | None = None
        self._runtime_inbound: deque[tuple[int, int]] = deque()
        self._runtime_inbound_delivered: Counter[str] = Counter()
        self._runtime_inbound_seen = False
        # Write count last seen on the DSP's mailbox word cell. The resident
        # sends by writing the tag then the word, so the word's write is the
        # completed message - the same edge the host side commits on.
        self._dsp_mailbox_writes = 0
        self.dsp_originated_messages = 0
        self.dsp_originated_tags: Counter[str] = Counter()
        self._connected_event_queued = False
        # Diagnostic compatibility only. A line connection or a host-side
        # spectral score is not a result produced by the downloaded DSP.
        self.legacy_carrier_fallback = legacy_carrier_fallback
        self._carrier_source: str | None = None
        self.error: str | None = None
        self._x86_ticks = 0
        self.rx_samples = list(rx_samples or [])
        self._rx_samples_queued = False
        self._rx_samples_codec_queued = False
        self.dial_digits = ""
        # Which end of the pair this one is. A switched call learns its role
        # from the line, by ringing. A leased pair has no exchange and no
        # ring: the board decides it with option switch 5, which is auto
        # answer, and the end that answers is the one strapped to. A command
        # still overrides the strap, as typing `ATD` at the answering end
        # does on the bench.
        self.auto_answer = auto_answer
        self._commanded_role: str | None = None
        self.daa = daa
        self.sip = sip
        self.line = line
        self._audio_only = bool(line is not None and line.audio_only)
        self._codec_registers_seen: list[int] | None = None
        self._codec_clock_seen: tuple[Any, Any] | None = None
        self._codec_register_history: list[dict[str, Any]] = []
        self._line_digital = bool(line is not None and line.digital)
        self.codec = codec
        self.ring = ring
        self.exchange = exchange
        # With both a modeled loop and a SIP session, the loop goes in front
        # of the instrument: the number the exchange decodes off the line is
        # what places the INVITE, and the network's answer is what the loop
        # then carries. Without the exchange the SIP session keeps its own
        # path, where the digits come from the parsed AT command instead.
        self._sip_line = (
            SipLine(sip=sip, exchange=exchange, line_rate=LINE_RATE)
            if sip is not None and exchange is not None
            else None
        )
        self._instructions = 0
        self._exchange_instructions = 0
        self._exchange_codec_mark = 0
        self._exchange_codec_last = 0
        self._exchange_idle = 0
        # Experimental SIP-only extraction batching; never batches DSP clocks.
        self._sip_codec_batch = os.environ.get('COURIER_SIP_CODEC_BATCH') == '1'
        self._exchange_tx_index = 0
        self._exchange_rx_samples: deque[int] = deque()
        self._dial_tone_digit: str | None = None
        self._dial_digits_commanded = ""
        self._codec_instructions = 0
        # DSP cycles owed, carried between batches so the average ratio stays
        # exact. It goes negative when a batch's last instruction overshoots.
        self._dsp_cycle_debt = 0.0
        self._native_mailbox_service = os.environ.get("COURIER_NATIVE_MAILBOX_SERVICE") == "1"
        self._native_mailbox_services = 0
        # Recent cycles per instruction, to size each step call.
        self._dsp_cpi = 1.35
        # The board's own ratio, so a re-pin reaches the scheduler. It starts
        # at the 302/403's and `set_timebase` moves it when the firmware's
        # timer constant identifies a different board.
        self.timebase: Timebase = DEFAULT_COURIER
        self.dsp_cycles_per_x86 = DEFAULT_COURIER.dsp_cycles_per_x86
        self._line_instructions = 0
        self._line_service_skipped = 0
        # The ASIC's 16-bit status latch, as the CPU reads it at 0x5c/0x5e.
        # Not a C50 register: see `_publish_connected_event`.
        self._status_latch = 0
        # The last DXR write count the socket line was paced against. The
        # AC01's frame clock, not the CPU's instruction count.
        self._line_codec_last = 0
        self._line_tx_index = 0
        self._audio_line_trace: deque[dict[str, Any]] = deque(maxlen=512)
        self._audio_codec_frames = 0
        self._audio_line_samples_due = 0.0
        self._line_rx_samples: deque[int] = deque()
        self._line_rx_peak = 0
        self._codec_queue_peak = 0
        # Peak handed to the *current* core, and when. Compared against
        # _core_rebuilt_at, these say whether non-zero line audio reached the
        # C50 that is running now.
        self._codec_handed_peak = 0
        self._codec_handed_at = 0
        self._core_rebuilt_at = 0
        self._codec_replayed = 0
        self._codec_in_peak = 0
        self._codec_handed_ever = 0
        # Input still in flight: raw line samples for clocked socket input,
        # preconverted codec words for the legacy receive paths.
        self._codec_in_flight: deque[int] = deque()
        self._carrier_probe: deque[int] = deque()
        self._carrier_probe_frames = 0
        self._carrier_best_score = 0.0
        self._rate_trace_enabled = False
        self._sip_tx_index = 0
        # The socket line's own digit receiver. See `_service_line_frame`:
        # with no exchange on this path, the digits on the wire are the only
        # signal that the firmware has started dialing.
        self._line_dtmf = DtmfDecoder(sample_rate=LINE_RATE)
        self._last_digit_at: int | None = None
        # Whether the exchange has put the two subscribers on the same path.
        # This is not a per-end decision: see `_advance_call_state`.
        self._reset_log: list[dict[str, int]] = []
        # Power-on is a reset: the mask ROM has its startup to run before the
        # first NMI can dispatch anywhere useful.
        self._dsp_restarted = True
        self._call_state = CALL_IDLE
        self._peer_ring_last = False
        self._peer_ring_runs: list[int] = []
        # What the called subscriber's bell does once the switch has the
        # number. `LineExchange` already models the sequence - collect until
        # the interdigit timeout, spend `routing_ms` setting the call up, then
        # ring - and its own defaults are the one source for the timings.
        #
        # It has to be a cadence, not a level. The frame below used to assert
        # ringing for as long as the seizure was a dialing one, which is true
        # for the rest of the call, and `machine.py` drives the ring detect bit
        # on port 0x14 straight from it: the answer machine at 0x70fb4 waits on
        # an edge in every state, so a bit that goes high and stays high parks
        # it in its first state exactly as a floating one does.
        self._called_ring = RingSource(
            start_ms=LineExchange.interdigit_ms + LineExchange.routing_ms)
        # Band-limited rather than a hold: the modem's transmit is tones and
        # modulation, and the images a hold leaves at 6:5 land inside the
        # band the far end demodulates in.
        # Both are 8 kHz now, and PolyphaseResampler passes equal rates
        # through untouched, so the SIP leg costs no conversion at all. It used
        # to cost two, out and back, for audio that was 8 kHz at both ends.
        self._sip_tx_rate = PolyphaseResampler(LINE_RATE, 8_000)
        self._sip_rx_rate = PolyphaseResampler(8_000, LINE_RATE)
        self._line_to_codec = LineToCodec(LINE_RATE)
        # The codec rate the receive queue's cushion was last laid at; None
        # until the first delivery, and again after anything empties the
        # queue or changes its rate. See _queue_line_audio.
        self._rx_cushion_rate: float | None = None
        # The other direction: what the datapump clocks out is at the codec's
        # rate, and the exchange, the peer link and SIP all speak the line's.
        self._codec_to_line = Resampler()
        self._exchange_line_buffer: list[int] = []
        # Wire the supervisor's runtime ports straight onto the DSP's I/O ports
        # instead of interpreting them. SPRU056D makes data 0x50-0x5f the C5x's
        # sixteen I/O ports PA0-PA15, so the ASIC is a register file with the
        # 80186 on one side and the DSP on the other; if the mapping is right,
        # the two firmwares run the protocol themselves.
        # Experimental, off by default. See docs/what-runs-and-what-blocks.md:
        # it measurably advances the DSP but does not complete a call, so it is
        # not yet the model - only evidence that the register-file reading of
        # the ASIC is the right one.
        self.asic_transparent = bool(os.environ.get("COURIER_ASIC_TRANSPARENT"))
        self._mirror_bytes = {}
        self._sip_rx_samples: deque[int] = deque()
        self._completion_probe = False

    def codec_sample_rate(self) -> float:
        """What the codec's own registers say it is converting at.

        Zero before the firmware has programmed them, which `LineToCodec`
        reads as "leave the samples alone".
        """
        return float(getattr(self.core, "codec_sample_rate", 0.0) or 0.0)

    def _final_line_tx_scan(self) -> dict[str, int]:
        """Nonzero count and peak over the core's entire line transmit array."""
        try:
            samples = self.core.line_tx_samples(0)
        except Exception:
            return {"final_tx_total": 0, "final_tx_nonzero": 0,
                    "final_tx_peak": 0, "final_tx_first_nonzero": -1}
        nonzero = [index for index, value in enumerate(samples) if value]
        # The array's own burst structure, so a gap on the wire can be told
        # from a gap the datapump actually produced. Indices are codec
        # samples of the current generation.
        bursts: list[tuple[int, int, int]] = []
        start = None
        silence = 0
        for index, value in enumerate(samples):
            if value:
                if start is None:
                    start = index
                silence = 0
            elif start is not None:
                silence += 1
                if silence > 200:
                    bursts.append((start, index - silence,
                                   max(abs(v) for v in samples[start:index - silence] or [0])))
                    start = None
                    silence = 0
        if start is not None:
            bursts.append((start, len(samples),
                           max(abs(v) for v in samples[start:] or [0])))
        return {
            "final_tx_total": len(samples),
            "final_tx_nonzero": len(nonzero),
            "final_tx_peak": max((abs(value) for value in samples), default=0),
            "final_tx_first_nonzero": nonzero[0] if nonzero else -1,
            "final_tx_bursts": [list(b) for b in bursts[:20]],
            "final_tx_burst_count": len(bursts),
        }

    def _take_line_audio(self) -> None:
        """Move the codec's new output onto the line, at the line's rate.

        `line_tx_samples` is the AC01/03 serial stream at its current conversion
        rate.  The datapump may use a different internal rate, but that is an
        ASIC/DSP detail and must not introduce another conversion here.
        """
        produced = self.core.line_tx_samples(self._exchange_tx_index)
        if not produced:
            return
        start = self._exchange_tx_index
        self._exchange_tx_index += len(produced)
        rate = self.codec_sample_rate()
        events = (self.core.line_tx_clock_events()
                  if hasattr(self.core, "line_tx_clock_events") else [])
        converted = []
        offset = 0
        boundaries = []
        for index, event_rate in events:
            if index <= start:
                rate = event_rate
            elif index < self._exchange_tx_index:
                boundaries.append((index - start, event_rate))
        # Drain at the clocks that generated the samples, rather than labeling
        # a mixed batch with the final codec rate after a firmware retune.
        for end, next_rate in boundaries + [(len(produced), rate)]:
            chunk = produced[offset:end]
            converted.extend(self._codec_to_line.convert(chunk, rate, LINE_RATE)
                             if rate else chunk)
            offset, rate = end, next_rate
        if boundaries:
            self._line_service["tx_batches_crossing_retune"] = (
                self._line_service.get("tx_batches_crossing_retune", 0) + 1)
        # Peak either side of the conversion. A stream that is nonzero going in
        # and zero coming out is a resampler fault; one that is near zero going
        # in is a datapump that is not transmitting, which is a different
        # question entirely.
        self._line_service["tx_consumed"] += len(produced)
        self._line_service["tx_index"] = self._exchange_tx_index
        self._line_service["tx_peak_codec"] = max(
            self._line_service["tx_peak_codec"],
            _peak(produced),
        )
        self._line_service["tx_peak_line"] = max(
            self._line_service["tx_peak_line"],
            _peak(converted),
        )
        self._exchange_line_buffer.extend(converted)

    def _clocked_line_input(self) -> bool:
        """ROM line PCM stays at 8 kHz until the native codec's ADC edge."""
        return bool(getattr(self, 'boot_rom_enabled', False)
                    and (getattr(self, 'line', None) is not None
                         or getattr(self, '_sip_line', None) is not None)
                    and hasattr(self.core, 'queue_line_rx'))

    def _queue_line_audio(self, samples: list[int]) -> None:
        """Feed line PCM to the ADC at its actual codec clock edge."""
        if not samples:
            return
        self._codec_in_peak = max(
            self._codec_in_peak, _peak(samples))
        rate = self.codec_sample_rate()
        clocked_input = self._clocked_line_input()
        converted = samples if clocked_input else self._line_to_codec.convert(samples, rate)
        if not clocked_input and converted and rate > 0 and rate != self._rx_cushion_rate:
            # The line arrives a frame at a time and the AC01 takes a sample
            # every period, so what the queue holds when a frame lands is its
            # low point - and where that settles depends only on where the two
            # streams happened to start. At 0-3 samples one read finds it
            # empty, the DSP takes a sample that was never on the line, and
            # every symbol after it is late by one: a dialled 403 pair lost its
            # answerer-to-caller data that way (A's queue underran 3.7M
            # instructions into data mode, and B's MNP reply decoded as noise
            # until a renegotiation), depending only on when it was dialled.
            # Top it up to RX_CUSHION_SAMPLES whenever the stream restarts -
            # first delivery, reset, rebuild, rate change - and never
            # mid-stream, where padding would be the same slip.
            serial = self.core.serial_state()
            pending = serial.get("codec_rx_queued", 0) - serial.get("codec_rx_consumed", 0)
            if pending < RX_CUSHION_SAMPLES:
                self.core.queue_codec_rx([0] * (RX_CUSHION_SAMPLES - max(0, pending)))
            self._rx_cushion_rate = rate
        if converted:
            # Measured after the last core rebuild. Legacy paths are already
            # converted here; clocked line input is still on its 8 kHz grid
            # and the native codec reports the peak after ADC conversion.
            # Keeping input-side evidence across a rebuild lets us establish
            # whether the tone arrived. The core's own codec_rx_peak
            # cannot answer "did the DSP get the dial tone": a fresh NativeC5x
            # is built at the call boundary and takes the counter and the
            # queued audio with it, so the peak reads zero afterwards whether
            # or not the tone ever arrived.
            peak = _peak(converted)
            if peak:
                self._codec_handed_peak = max(self._codec_handed_peak, peak)
                self._codec_handed_at = self._instructions
                # Not cleared by a rebuild, so the two together say whether the
                # audio went to the core that is still running or to one that
                # was thrown away.
                self._codec_handed_ever = self._instructions
            if clocked_input:
                self.core.queue_line_rx(converted)
            else:
                self.core.queue_codec_rx(converted)
            # Keep a copy of pending input so a rebuild does not swallow it.
            # Socket input is raw 8 kHz audio; legacy input is codec words.
            # The AC01 is on the C50's primary serial port and is not part of
            # the C50: it keeps
            # converting the line and shifting words at CLKX whether or not the
            # DSP is in reset, and the tone is still on the wire when the DSP
            # comes back. Trim using the raw FIFO size for clocked input or
            # the queued/consumed codec-word counters for legacy input.
            self._codec_in_flight.extend(converted)
            pending = (self.core.codec_state()["codec_rx_size"] if clocked_input else
                       self._serial_backlog("codec_rx"))
            while len(self._codec_in_flight) > max(0, pending):
                self._codec_in_flight.popleft()

    def _negotiation_audio_status(self) -> dict[str, int]:
        """Summarize the latest codec frame at the V.8 signaling frequencies."""
        written = self.core.line_tx_writes()
        samples = self.core.line_tx_samples(max(0, written - DAA_FRAME_SAMPLES))
        if not samples:
            return {"samples": 0, "rms": 0}
        status = {
            "samples": len(samples),
            "rms": round(math.sqrt(sum(sample * sample for sample in samples) / len(samples))),
        }
        for frequency in (980, 1180, 1300, 1875, 2100):
            cosine = sum(
                sample * math.cos(2 * math.pi * frequency * index / LINE_RATE)
                for index, sample in enumerate(samples)
            )
            sine = sum(
                sample * math.sin(2 * math.pi * frequency * index / LINE_RATE)
                for index, sample in enumerate(samples)
            )
            status[f"hz_{frequency}"] = round(math.hypot(cosine, sine) / len(samples))
        # CM and JM use the 300 bit/s V.21 low channel. A whole-frame DFT
        # cancels as the modem changes symbols, so score its 32-sample symbols
        # separately at the 980/1180 Hz mark and space frequencies.
        fsk_symbols = {980: 0, 1180: 0}
        fsk_strong = 0
        for first in range(0, len(samples) - 31, 32):
            symbol = samples[first : first + 32]
            scores = {}
            for frequency in fsk_symbols:
                cosine = sum(
                    sample * math.cos(2 * math.pi * frequency * index / LINE_RATE)
                    for index, sample in enumerate(symbol)
                )
                sine = sum(
                    sample * math.sin(2 * math.pi * frequency * index / LINE_RATE)
                    for index, sample in enumerate(symbol)
                )
                scores[frequency] = 2 * math.hypot(cosine, sine) / len(symbol)
            winner = max(scores, key=scores.get)  # type: ignore[arg-type]
            fsk_symbols[winner] += 1
            symbol_rms = math.sqrt(sum(sample * sample for sample in symbol) / len(symbol))
            if symbol_rms and scores[winner] >= symbol_rms:
                fsk_strong += 1
        status["v21_mark_symbols"] = fsk_symbols[980]
        status["v21_space_symbols"] = fsk_symbols[1180]
        status["v21_strong_symbols"] = fsk_strong
        return status

    def _observe_carrier_audio(self) -> None:
        """Detect the answer carrier in the real peer waveform.

        The resident C50 overlay supplies the line datapump and contains the
        carrier detector, but the native core does not yet execute that DSP
        path far enough to publish its result. The bridge fallback observes
        the recovered answer waveform centred near 1.875 kHz at the 9.6 kHz codec rate;
        accept that component (and the nominal 2.1 kHz ANSam component) only
        after a full 100 ms frame and only on an originating call.
        """
        if self._audio_only or not self.legacy_carrier_fallback:
            self._carrier_probe.clear()
            return
        if (
            self._connected_event_queued
            or self._call_overlay_active is False
            or self.daa is None
            or self.daa.operation not in ("dialing", "answer")
        ):
            return
        while len(self._carrier_probe) >= DAA_FRAME_SAMPLES:
            samples = [self._carrier_probe.popleft() for _ in range(DAA_FRAME_SAMPLES)]
            self._carrier_probe_frames += 1
            energy = math.sqrt(sum(sample * sample for sample in samples) / len(samples))
            if energy < 500:
                continue
            scores: list[float] = []
            for frequency in (1300, 1875, 2100):
                cosine = sum(
                    sample * math.cos(2 * math.pi * frequency * index / LINE_RATE)
                    for index, sample in enumerate(samples)
                )
                sine = sum(
                    sample * math.sin(2 * math.pi * frequency * index / LINE_RATE)
                    for index, sample in enumerate(samples)
                )
                scores.append(math.hypot(cosine, sine) / len(samples))
            self._carrier_best_score = max(self._carrier_best_score, *scores)
            # The answer-side detector sees the peer's 1300 Hz calling
            # indicator after the codec/TDM path, where the measured score is
            # about 52 in this linked pair.  Keep the originator threshold
            # conservative, but accept the answer-side floor with margin.
            threshold = 180 if self.daa.operation == "dialing" else 45
            if max(scores) >= threshold:
                self._publish_connected_event()
                return

    def _find_call_overlay(self) -> bytes | None:
        matches: list[tuple[int, bytes]] = []
        for origin, segment in self.image.dsp_program_segments():
            # Later builds move the overlay entry a few words while retaining
            # the same destination bank.  Find the invariant prologue rather
            # than assuming main211's source address.
            first = 0
            while True:
                first = segment.find(C50_CALL_OVERLAY_SIGNATURE, first)
                if first < 0:
                    break
                if first % 2:
                    first += 2
                    continue
                source = origin + first // 2
                size = (C50_CALL_OVERLAY_DESTINATION - source) * 2
                target = int.from_bytes(segment[first + 4 : first + 6], "little")
                linked = target == C50_CALL_OVERLAY_DESTINATION + C50_CALL_OVERLAY_BRANCH
                if size > 0 and first + size <= len(segment) and linked:
                    matches.append((abs(source - C50_CALL_OVERLAY_SOURCE), segment[first : first + size]))
                first += 2
        if matches:
            return min(matches, key=lambda item: item[0])[1]
        return None

    def _v8_dispatch_addresses(self) -> tuple[int, ...]:
        """Every program address holding the V.8 state dispatcher.

        Which copy is live depends on whether an overlay is loaded, so the
        core is given all of them rather than one guess. Found by the same
        signature the call overlay uses, over the resident bank and every
        overlay the image declares.
        """
        found: list[int] = []
        # `dsp_program_segments` reports every image an XMF or a ROM can send,
        # resident first, so the overlays are already here; appending them
        # again from `dsp_overlays` listed each one twice.
        banks: list[tuple[int, bytes]] = list(self.image.dsp_program_segments())
        for origin, segment in banks:
            first = 0
            while True:
                first = segment.find(C50_CALL_OVERLAY_SIGNATURE, first)
                if first < 0:
                    break
                if not first % 2:
                    found.append(origin + first // 2)
                first += 2
        return tuple(sorted(set(found)))

    def _activate_call_overlay(self, selector: int) -> None:
        if self._call_overlay_active or self._call_overlay is None:
            return
        if not hasattr(self.core, "load_program"):
            return
        if hasattr(self.core, "schedule_call_overlay"):
            self.core.schedule_call_overlay(
                self._call_overlay, C50_CALL_OVERLAY_DESTINATION,
                self._call_register_values(), selector,
            )
        else:
            self.core.load_program(self._call_overlay, C50_CALL_OVERLAY_DESTINATION)
            # The download window and running TDM latches share these pins.
            for port in range(0x50, 0x60):
                self.core.set_io(port, 0)
            if hasattr(self.core, "set_call_tdm_active"):
                self.core.set_call_tdm_active(True)
        self._call_overlay_active = True
        # main211 enters the call overlay after its only DSP bootstrap.  A
        # pre-recorded line therefore cannot rely on the bootstrap path to
        # publish its samples to the ASIC codec queue.
        if (
            self.rx_samples
            and hasattr(self.core, "queue_codec_rx")
            and not self._rx_samples_codec_queued
        ):
            self._queue_line_audio(self.rx_samples)
            self._rx_samples_codec_queued = True

    @staticmethod
    def _c50_word(value: int) -> int:
        return ((value & 0xFF) << 8) | ((value >> 8) & 0xFF)

    def _call_register_values(self) -> list[int]:
        defaults = {
            0x13: 0x0100,
            0x15: 0x0000,
            0x16: 0x0000,
            0x19: 0x0D02,
            0x1A: 0x0030,
            0x1B: 0x080C,
            0x1F: 0x0080,
        }
        return [
            self._c50_word(self.asic_registers[register])
            if register in self.asic_registers
            else default
            for register, default in defaults.items()
        ]

    def _publish_call_registers(self) -> None:
        for register, value in zip(
            (0x13, 0x15, 0x16, 0x19, 0x1A, 0x1B, 0x1F),
            self._call_register_values(),
            strict=True,
        ):
            # The board's own dispatcher at DSP word 839b treats a tag as an
            # index into a 121-entry jump table, not as a destination address,
            # and discards anything above 7f. Hardware confirms it: see
            # docs/dsp-rom-probe.md, "A repeatable host write". This call is
            # therefore a convenience for seeding the modelled C50's call
            # registers, not a model of the board's write path.
            self.core.host_write(register, value)

    def _schedule_call_entry(self) -> None:
        if hasattr(self.core, "schedule_line_frame_entry"):
            self.core.schedule_line_frame_entry(0x2295)
        else:
            self.core.set_pc(0x2295)

    def _resume_armed_call(self) -> None:
        if not self._v8_armed:
            return
        self._call_resume_state = self.core.state()
        if hasattr(self.core, "trace_data_writes"):
            self.core.trace_data_writes(True)
            self._rate_trace_enabled = True
        answering = self.daa is not None and self.daa.operation == "answer"
        selector = 0x0000 if answering else 0x0002
        if self.legacy_carrier_fallback and answering and hasattr(self.core, "set_v8_answering"):
            self.core.set_v8_answering(True)
        elif self.legacy_carrier_fallback and not answering and hasattr(self.core, "set_v8_calling"):
            self.core.set_v8_calling(True)
        # Any line samples collected before the call overlay are call-progress
        # audio, not V.8. Do not let them precede the first peer frame in the
        # codec FIFO.
        self._line_rx_samples.clear()
        self._activate_call_overlay(selector)
        if answering:
            # The early answer indication can be consumed by the bootstrap
            # callback. Replay the connected/status edge once the overlay is
            # active so the resident supervisor sees it through its runtime
            # table, as the originating side does.
            if self._connected_event_queued:
                self._queue_runtime_message(0x0009, 0x0000)
                self._queue_runtime_message(0x0044, 0x0001)
                self._queue_runtime_message(0x004D, 0x0001)
                self._queue_runtime_message(0x001D, 0x0000)
            # Answer-side ready replies become visible only after the call
            # overlay owns the runtime callback; publishing them at answer
            # qualification is consumed by the bootstrap callback instead.
            self._queue_runtime_message(0x0002, 0x0000)
            self._queue_runtime_message(0x0003, 0x0000)
        if not hasattr(self.core, "schedule_call_overlay"):
            self._publish_call_registers()
            if hasattr(self.core, "set_data"):
                self.core.set_data(0x006F, selector)
        self._schedule_call_entry()
        self._call_resume_pending = False

    def _maybe_start_answer_engine(self) -> None:
        """Start the native datapump fallback for a qualified answer.

        main211's supervisor emits the originate register block itself, but
        the recovered DSP answer path that initiates this transition is not
        yet executed end to end by the native core. The resulting transition is
        the same atomic call-register publication used by originate: the resident
        overlay is entered on the next frame boundary. This deliberately
        does not report a result code or carrier; those remain firmware-owned.
        On the ROM path the bridge sends ready signals but lets the CPU
        firmware drive overlay loading itself.
        """
        if self._audio_only:
            return
        if (
            self._v8_armed
            or self._call_resume_pending
            or self._call_overlay_active
            or self.daa is None
            or self.daa.operation != "answer"
            or not self.daa.detector_qualified
        ):
            return
        self._v8_armed = True
        self._asic_call_engine_started = True
        if not self.boot_rom_enabled:
            self._call_resume_pending = True
        else:
            # The two coprocessor-ready latches. Setting
            # `_asic_call_engine_started` above suppresses the 0x82
            # acknowledgement path in `_observe_asic_command`, and the ROM
            # path does not enter `_resume_armed_call`, which is where the
            # answer side otherwise publishes them - so without this the
            # answering end reports neither and waits for a latch that never
            # arrives. They are the ASIC's acknowledgement of the start
            # strobe, which does not depend on which end placed the call:
            # `_maybe_start_originate_engine` publishes the same pair.
            self._queue_runtime_message(0x0002, 0x0000)
            self._queue_runtime_message(0x0003, 0x0000)
        if self._call_overlay is not None and self.asic_registers.get(0x82) == 0x00A0:
            # Answer uses the same ASIC release edge as originate; the
            # supervisor leaves the line held while the detector qualifies.
            self.asic_registers[0x82] = 0x0060
        # The ASIC publishes call-up when the answer engine commits, before
        # the supervisor's command-mode carrier timeout expires.  In a linked
        # line, line.connected is the board-level evidence that this is a real
        # call rather than a bare ATA with no far end.
        if self.line is not None and self.line.connected:
            self._publish_connected_event()

    def _maybe_start_originate_engine(self) -> None:
        """Start the call engine for a linked-line originate.

        On a leased line there is no exchange and no dialing; the originate
        side qualifies on line presence alone, mirroring the answer path.
        On the ROM path the bridge sends the ASIC ready signals but lets
        the CPU firmware drive overlay loading itself.

        A dialed call is the other shape of the same seizure, and it was not
        admitted here: once the line's digit receiver moves the operation to
        "dialing" this returned on every call and the originating end never
        armed. What it must not do is arm *during* dialing, which would put CM
        on the line under the digits. A real originating modem dials, waits,
        and starts V.8 when the far end is there, so a dialing seizure
        qualifies once the called party has answered.
        """
        if self._audio_only:
            return
        if (
            self._v8_armed
            or self._call_resume_pending
            or self._call_overlay_active
            or self.line is None
            or self.daa is None
            or not self.daa.detector_qualified
        ):
            return
        dialed_call = self.daa.operation == "dialing"
        if dialed_call:
            if not self.line.peer_off_hook:
                return
        elif self.daa.operation != "originate":
            return
        elif self._commanded_role == "originate":
            # A dial command has seized the loop but its digits have not gone
            # out yet.  Do not mistake that interval for a leased originate:
            # the far end may already be off hook (for example an ATA test
            # peer), but the switched-call datapump belongs after dialing.
            return
        self._v8_armed = True
        self._asic_call_engine_started = True
        if self.boot_rom_enabled and dialed_call:
            # Nothing to publish. The resident asks for its datapump itself:
            # host tag 0x17 arms answer-tone qualification (0x9ba1 -> 0x9cf3),
            # 0x9d2a starts V.8, and only the JM decoder's dispatch at 0x8e3e
            # sends 0x47,6, once the code overlay 6 replaces is finished with.
            # Requesting it here downloaded over the running tone task.
            pass
        else:
            self._queue_runtime_message(0x0002, 0x0000)
            self._queue_runtime_message(0x0003, 0x0000)
        if not self.boot_rom_enabled:
            self._call_resume_pending = True

    def _dump_dsp_memory(self) -> None:
        """Diagnostic: write the DSP's program and data memory to the directory in
        COURIER_DSP_DUMP, for a core that was rebuilt and downloaded during the run."""
        target = os.environ.get("COURIER_DSP_DUMP")
        if not target or not hasattr(self.core, "program"):
            return
        directory = Path(target) / str(os.getpid())
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "analog-dsp-program.bin").write_bytes(b"".join(
            self.core.program(address).to_bytes(2, "little") for address in range(0x10000)))
        if hasattr(self.core, "first_exec"):
            (directory / "analog-dsp-first-exec.bin").write_bytes(b"".join(
                self.core.first_exec(address).to_bytes(8, "little") for address in range(0x10000)))
        (directory / "analog-dsp-data.bin").write_bytes(b"".join(
            self.core.data(address).to_bytes(2, "little") for address in range(0x10000)))

    def _arm_core_traces(self) -> None:
        """Apply the requested PC range and data-write filter to the current core.

        The DSP is rebuilt at every line-operation reset (two or three per call),
        so this runs again after each rebuild; a range set only at construction
        is gone before the training signal starts.
        """
        if os.environ.get("COURIER_DSP_DUMP") and hasattr(self.core, "set_coverage"):
            self.core.set_coverage(True)
        # COURIER_DSP_TRACE_REGISTER=0x25 records the writes to that memory-
        # mapped register, written to COURIER_DSP_TRACE_FILE (JSON lines, one
        # per core) as each core is retired.
        traced = os.environ.get("COURIER_DSP_TRACE_REGISTER")
        if traced and hasattr(self.core, "trace_register"):
            self.core.trace_register(int(traced, 0), 4_000_000)
        if self.trace_rom_link_errors and hasattr(self.core, 'set_pc_capture'):
            from .rom_rate_trace import BIT_CAPTURES
            # This DSP has one capture slot. The rate pilot may replace the
            # RX profile, but the observer must signature-check its rows.
            pc, _, _, cells, _ = BIT_CAPTURES[self.rate_bit_source]
            self.core.set_pc_capture(pc, list(cells))
        if self._dsp_trace_range is not None and hasattr(self.core, "set_pc_trace_range"):
            # A third C50 trace window, for a handler the two compiled-in
            # ranges do not cover.
            self.core.set_pc_trace_range(*self._dsp_trace_range)
        if self.dsp_write_watch is not None and hasattr(self.core, "set_data_trace_filter"):
            # Arm the write trace from construction rather than from the call
            # engine, which on 302/403 never starts.
            last = os.environ.get("COURIER_DSP_WATCH_LAST")
            if last and hasattr(self.core, "set_data_trace_range"):
                self.core.set_data_trace_range(self.dsp_write_watch, int(last, 16), True)
            else:
                self.core.set_data_trace_filter(self.dsp_write_watch, True)
            self.core.trace_data_writes(True)
            limit = os.environ.get("COURIER_DSP_TRACE_LIMIT")
            if limit and hasattr(self.core, "set_data_event_limit"):
                self.core.set_data_event_limit(int(limit))
            self._rate_trace_enabled = True

    def _configure_boot_rom(self) -> None:
        if self.is3453:
            from .board3453 import Board3453
            self.board3453 = Board3453(self)
            return
        if not self.boot_rom_enabled:
            if self.maps_onchip_rom:
                # XMF still needs the silicon's interrupt vectors, but must
                # not erase its preloaded resident or start the ROM loader.
                boot_rom.install(self.core)
            return
        self.core.configure_rom_codec()
        boot_rom.install(self.core)
        origin, resident = self.image.dsp_program_segments()[0]
        # The boot loader must write the resident, not execute a preloaded copy.
        self.core.load_program(bytes(len(resident)), origin)
        self.core.set_pc(0)

    def set_reset(self, asserted: bool) -> None:
        """Drive the shared C51/codec reset net at its real board level."""
        asserted = bool(asserted)
        if asserted:
            window = self._windows[self.transfer.first_strobe]
            self._download_destination = window[0] | (window[1] << 8)
        if asserted and not self._reset_asserted:
            # The physical codec/DAA keeps clocking while its DSP is reset.
            # Tell it before core.reset(), tracing or a download can block.
            self._sync_physical_control(resetting=True)
            self._reset_log.append({
                "frame": self.line.frames if self.line is not None else -1,
                "instructions": self._instructions,
                "tx_written": self._exchange_tx_index,
            })
            self.float_runtime_bus()
            self.core.reset()
            self._set_scheduling_batch(self._configured_batch, 'dsp-reset')
            if getattr(self, "board3453", None) is not None:
                self.board3453.reset()
            self._rx_cushion_rate = None
            # `reset` clears the core's sample arrays. The output cursors index
            # those arrays, so they restart at zero too - the same rule the
            # rebuild path below already follows. A call asserts this net two
            # or three times as the supervisor reloads the datapump, and a
            # cursor left behind points past everything the new program writes:
            # `_take_line_audio` then reads an empty slice until the array has
            # grown past the stale index, so the whole start of each generation
            # is skipped. That is a silent transmitter on the side whose audio
            # falls inside the skipped span, and a quiet one on the side whose
            # audio only partly does.
            self._exchange_tx_index = 0
            self._line_tx_index = 0
            self._sip_tx_index = 0
            self._line_codec_last = 0
            self._audio_codec_frames = 0
            # Converted audio downstream of those cursors belongs to the
            # datapump that has just been reset. Keeping it meant the line
            # carried the old program's output after the new one had started:
            # on the answering end it put a stale 0.79 s of tone bursts in
            # front of the answer tone, which is audible as the tone starting,
            # breaking off and starting again.
            self._exchange_line_buffer.clear()
            self._audio_line_samples_due = 0.0
            self._configure_frame_interrupt()
            self._loader_started = False
            self._loader_nmi_seen = False
            # The part restarts at program 0x0000 and runs the mask ROM's
            # startup from there. `_settle_nmi_dispatch` waits for it.
            self._dsp_restarted = True
            self.launched = False
            self.active = False
            self.bootstrap = bytearray()
            self.bootstrap_match = None
        self._reset_asserted = asserted

    def set_cpu_int1(self, asserted: bool) -> None:
        """CPU P1.7 (pin 50) drives active-low DSP INT1 (pin 38)."""
        was_asserted = getattr(self, "_cpu_int1_asserted", False)
        self._cpu_int1_asserted = bool(asserted)
        if asserted and not was_asserted and not self._reset_asserted:
            self.core.interrupt(0)

    def pulse_nmi(self) -> None:
        """The CPU's NMI pin into the DSP, on CPU pin 56 / DSP pin 42.

        The supervisor's downloader pulses this to enter the mask ROM's
        bootstrap loader, with the reset line held released throughout. The
        part keeps its program, its data, its registers and whatever the
        codec has clocked into it: an NMI vectors, it does not clear. Only
        the loader's own bookkeeping restarts, so the next transfer is read
        as a fresh one.

        This used to arrive as `set_reset`, which tore all of that down two
        or three times a call. See docs/board-verified-403.md.
        """
        self._loader_started = False
        self.bootstrap = bytearray()
        self.bootstrap_match = None
        if getattr(self, "board3453", None) is not None:
            self.core.set_io(0x58, self._download_destination)
            self.core.nmi()
            self._loader_nmi_seen = True
            return
        if hasattr(self.core, "nmi"):
            self.core.set_io(0x58, self._download_destination)
            self._settle_nmi_dispatch()
            self.core.nmi()
            self._loader_nmi_seen = True

    def _settle_nmi_dispatch(self) -> None:
        """Let the DSP run its post-reset startup before the NMI reaches it.

        The mask ROM's NMI slot at program `0x0024` is `lamm @6a ; bacc`: it
        dispatches through a *data* cell rather than a fixed address, and the
        ROM's own startup is what puts the parallel loader's entry `0x0610`
        there - three instructions after `RS` releases.

        On the board the DSP has been executing since the reset edge and the
        80186 gets to its NMI write microseconds later, so that cell is always
        current by the time the pin moves. Here the DSP is stepped in batches
        driven by the CPU, so at the moment of that write it may not have
        executed since the reset at all, and the NMI dispatched through a cell
        that was either zero (cold start) or still holding the *previous*
        generation's resident handler at `0x81ae` (the mid-call reload - `RS`
        does not clear DARAM, on the part or here). Either way it branched
        somewhere that is not the loader, fell through the vector table, and
        parked at `0x06dc`, which is the mask ROM's *serial* bootstrap spin:

            06d8  xpl  @22, #00c0   ; toggle SPC XRST and RRST
            06db  clrc tc
            06dc  bcndd 06dc, ntc   ; spin until TC
            06de  bit  10, @22      ;   TC = SPC RRDY

        waiting on a serial word nothing was going to send. Every run of this
        loader ended there.

        So the wait is for the startup, not for a value: it runs only when the
        part has been reset since the last pulse, and then until the ROM has
        re-armed the vector. With no reset in between, the cell belongs to
        whatever is running and must be left alone - a pulse during a call has
        to dispatch to the resident's own handler.
        """
        if not self._dsp_restarted or not hasattr(self.core, "data"):
            return
        for _ in range(64):
            if self.core.data(C51_NMI_DISPATCH_CELL) == C51_ROM_NMI_ENTRY:
                self._dsp_restarted = False
                return
            self.core.step(1)
        raise RuntimeError(
            "C51 mask ROM did not arm its NMI vector after reset "
            f"(@{C51_NMI_DISPATCH_CELL:02x}="
            f"{self.core.data(C51_NMI_DISPATCH_CELL):04x}, "
            f"want {C51_ROM_NMI_ENTRY:04x}, "
            f"pc={self.core.state()['pc']:04x})"
        )

    def _rom_loader_armed(self, pc: int | None = None) -> bool:
        """Whether a byte on the command port is really a loader strobe.

        Port `0x18` is not the mask-ROM loader's alone: a supervisor routine
        at CPU `0x95a54`-`0x95a6c` walks a single bit along it and mirrors it
        to `0x1a` - `..0x20, 0, 1, 0, 2, 0, 4, 8, 0x10, 0x20..` - so a byte
        of `1`, `2` or `4` from that loop is not a transfer command at all.

        The C51 only ever looks at `@56` inside the loader loop the recovered
        mask ROM keeps at `0638`-`0652`:

            0638  bit 2, @56 / bcnd 0651, tc   ; the finish strobe
            063b  bit 0, @56 / bcnd 0638, ntc  ; wait for strobe 1
            063e  rpt #3 / bldp *+             ; take group 1
            0640  lacl #01 / samm @56          ; acknowledge it
            0645  bit 1, @56 / bcnd 0645, ntc  ; wait for strobe 2
            0648  rpt #3 / bldp *+ ...         ; take group 2, acknowledge
            064d  bd 0638                      ; back to the top

        Anywhere else - resident code at `810a`, a mask-ROM vector at `0008`
        after the part has been restarted, the exit path at `0653` that
        branches into the downloaded program - nothing is polling `@56`, so
        there is nothing to commit and no acknowledgement will ever come.
        Before the loader has been started at all the first commit is what
        synchronizes it, so that case is armed by definition.
        """
        if not self._loader_started:
            return True
        return (self.core.pc() if pc is None else pc) in C51_ROM_LOADER_LOOP

    def _start_rom_loader(self) -> None:
        if not self.boot_rom_enabled or self._loader_started:
            return
        # Standalone bridge users have no 80186 latch; their first transfer
        # edge implies the reset release that the complete machine models.
        if self._reset_asserted:
            self.set_reset(False)
        self._settle_nmi_dispatch()
        self.core.set_io(0x58, self._download_destination)
        if not self._loader_nmi_seen:
            # Standalone bridge users do not have an 80186 latch callback.
            # The complete machine reaches here after pulse_nmi(), so firing
            # another NMI would interrupt the ROM entry with itself.
            self.core.nmi()
            self._loader_nmi_seen = True
        for _ in range(4096):
            if self.core.state()["pc"] in (0x0638, 0x0639, 0x063B):
                break
            self.core.step(1)
        else:
            state = self.core.state()
            raise RuntimeError(
                "C51 ROM loader did not reach its ASIC poll "
                f"(pc={state['pc']:04x}, nmi_seen={self._loader_nmi_seen}, "
                f"reset={self._reset_asserted}, io56={self.core.io(0x56):04x}, "
                # The dispatch cell is data, not an I/O port: this used to
                # report `io(0x6a)`, which is unseeded and answers 0xffff
                # whatever the part is doing.
                f"@6a={self.core.data(C51_NMI_DISPATCH_CELL):04x}, "
                f"stack={self.core.stack()[:3]})"
            )
        self._loader_started = True

    def _serial_backlog(self, prefix: str) -> int:
        """Words queued to the DSP's serial receiver and not yet consumed."""
        backlog = getattr(self.core, "serial_backlog", None)
        if backlog is not None:
            return backlog(prefix == "codec_rx")
        serial = self.core.serial_state()
        return serial.get(f"{prefix}_queued", 0) - serial.get(f"{prefix}_consumed", 0)

    def _port_writes(self, port: int) -> int:
        """Writes the DSP has made to `port`, from whichever core is attached."""
        count = getattr(self.core, "io_port_writes", None)
        if count is not None:
            return count(port)
        return self.core.io_port_stats([port]).get(f"0x{port:02x}", {}).get("writes", 0)

    def _commit_rom_group(self, strobe: int) -> None:
        self._start_rom_loader()
        before = self._port_writes(0x56)
        if strobe in self._windows:
            window = self._windows[strobe]
            # The CPU sees two byte-wide banks at 40..4e and 50..5e.  On the
            # C51 side those are one contiguous eight-word ASIC register file:
            # the ROM loader sets AR6 to 58 once, then its first four-word
            # BLDP leaves it at 5c for group 2.  Publishing both groups at 58
            # silently replaces bank 1 and leaves every second program block
            # at the ASIC's all-ones reset value.
            dsp_base = 0x58 + 4 * (strobe - self.transfer.first_strobe)
            for index in range(0, 8, 2):
                self.core.set_io(dsp_base + index // 2,
                                 window[index] | (window[index + 1] << 8))
        self.core.set_io(0x56, strobe)
        step_until = getattr(self.core, "step_until_port_written", None)
        if step_until is not None:
            if step_until(0x56, before, 4096):
                return
        else:
            for _ in range(4096):
                self.core.step(1)
                if self._port_writes(0x56) > before:
                    return
        raise RuntimeError(f"C51 ROM loader did not acknowledge strobe {strobe}")

    def _configure_frame_interrupt(self) -> None:
        if self.boot_rom_enabled:
            # 0xffff selects hardware vectoring through PMST.IPTR and the ROM.
            self.core.configure_line_frame_interrupt(C50_ROM_FRAME_IRQ, 0xFFFF)
            return
        if getattr(self.image, "supervisor_offset", 0) == 0x17BB0:
            if hasattr(self.core, "configure_line_frame_interrupt"):
                self.core.configure_line_frame_interrupt(5, 0x0206)
            return
        if (
            hasattr(self.core, "configure_line_frame_interrupt")
            and self.expected_bootstrap[
                C50_TDM_ISR * 2 : C50_TDM_ISR * 2 + len(C50_TDM_ISR_SIGNATURE)
            ] == C50_TDM_ISR_SIGNATURE
        ):
            self.core.configure_line_frame_interrupt(
                C50_TDM_IRQ, self.image.dsp_program_segments()[0][0] + C50_TDM_ISR
            )
            return
        origin = self.image.dsp_program_segments()[0][0]
        if hasattr(self.core, "configure_line_frame_interrupt") and origin:
            # A flash ROM has no origin-0000 image at all - its four overlays
            # enter at 8000, 9d00, b000 and dc00 - so its vectors sit at the
            # top of the resident bank rather than in low program memory. The
            # core vectors a hardware interrupt to (iptr << 11) | ((irq+1) << 1),
            # which is 000c for irq 5 with iptr zero: unloaded memory, and the
            # part runs away instead of servicing anything. Point it at the
            # same slot inside the bank the supervisor actually downloaded.
            self.core.configure_line_frame_interrupt(
                C50_ROM_FRAME_IRQ, origin + C50_ROM_FRAME_VECTOR
            )

    def note_dte_command(self, command: bytes) -> None:
        """Observe a command the firmware parses for itself.

        The ROM DTE path hands characters to the firmware's own attention
        detector, so nothing here ever sees the text. Reading the same line
        the terminal typed costs the firmware nothing and is the only way the
        line model learns which end of a leased pair this one was made.
        """
        text = command.decode("ascii", "ignore").upper()
        self._note_commanded_role(text)
        if "&T1" in text:
            self._t1_requested = True
            self._rx_acquisition_assisted = False
        elif "&T0" in text or text in ("H", "H0", "ATH", "ATH0"):
            self._t1_requested = False

    def _maybe_assist_t1_acquisition(self, serial: dict[str, int]) -> None:
        """Open only the demod decision gate after the loop path is proven.

        This is an explicit diagnostic escape hatch, not an emulation of the
        carrier detector.  It leaves the firmware's matched filter and every
        receive decision after ``0xa2c6`` intact, so TX and RX DSP code can be
        exercised while the analogue acquisition model is still incomplete.
        """
        if (
            self.rx_acquisition_assist
            and self._t1_requested
            and not self._rx_acquisition_assisted
            and serial.get("line_tx_nonzero", 0) >= 64
            and serial.get("hybrid_frames", 0) >= 64
            and serial.get("drr_reads", 0) >= 1_000
            and serial.get("codec_rx_peak", 0) >= 0x1000
        ):
            self.core.set_data(0x006f, self.core.data(0x006f) | 0x0008)
            self._rx_acquisition_assisted = True

    def _note_commanded_role(self, text: str) -> None:
        """Record whether the operator made this end the answerer or the caller.

        The supervisor's attention front-end strips the leading ``AT`` before
        the command reaches us, so an answer arrives as ``A`` from a terminal
        and as ``ATA`` from a direct caller. ``&L1`` on its own says nothing
        about the role and leaves the last one standing; ``H`` puts the end
        back to undecided, as hanging up does on the bench.
        """
        if text in ("H", "H0", "ATH", "ATH0"):
            self._commanded_role = None
            return
        if text in ("A", "ATA"):
            self._commanded_role = "answer"
        else:
            marker = text.find("D")
            if marker < 0 or text.startswith("&"):
                return
            self._commanded_role = "originate"
        if (
            self.exchange is None
            and self.daa is not None
            and self.daa.off_hook
            and self.daa.operation in ("originate", "answer")
        ):
            # Leased-line order: `&L1` seizes the pair before the operator
            # says which end this is, so the role arrives after the relay has
            # already closed. Nothing re-seizes, so take the role here.
            self.daa.operation = self._commanded_role

    def arm_dial_tones(self, command: bytes) -> None:
        text = command.decode("ascii", "ignore").upper()
        self._note_commanded_role(text)
        if self._audio_only or self.exchange is not None:
            # With a modeled line the command is the firmware's alone. It
            # parses the dial string, seizes the loop through its own hook
            # relay, qualifies dial tone from its own detector count and
            # sequences its own digits; reading the text here could only
            # duplicate or pre-empt that. Only the role above is kept, and
            # that decides nothing until the firmware closes the relay.
            return
        # The supervisor's attention front-end strips the leading ``AT``
        # before calling us, so a real terminal supplies ``A`` here. Tests
        # and direct bridge users may still pass the complete ``ATA`` form.
        if text in ("A", "ATA"):
            if self.daa is not None:
                self.daa.seize("answer")
                if self.line is not None and self.line.connected:
                    # The connected line has already supplied the detector
                    # evidence by the time ATA is parsed.  Let the ASIC answer
                    # engine commit before the command parser's short
                    # carrier-timeout emits NO CARRIER.
                    self.daa.qualified_samples = 5 * DAA_FRAME_SAMPLES
                    self._publish_connected_event()
            return
        marker = text.find("D")
        if marker < 0:
            return
        dial = text[marker + 1 :]
        if dial.startswith(("T", "P")):
            dial = dial[1:]
        self.dial_digits = "".join(ch for ch in dial if ch in "0123456789*#ABCD")
        if self.daa is not None:
            self.daa.seize("originate")
            if self.line is not None and self.line.connected:
                # A dedicated line link represents an already-present loop;
                # the originating side hears central-office dial tone as soon
                # as its hook relay seizes it, before the first frame exchange.
                self.daa.line_state = "dial-tone"
            if self.dial_digits and self.daa.dial_tone_present:
                # The physical DAA continues sampling while the supervisor
                # parses ATD.  Make the five-frame detector window available
                # to the C50 before its short command-mode timeout expires.
                samples = self.daa.render(DAA_FRAME_SAMPLES * 5)
                if self._call_overlay_active and hasattr(self.core, "queue_codec_rx"):
                    self._queue_line_audio(samples)
                else:
                    self.core.queue_serial_rx(samples)

    def set_line_hook(self, off_hook: bool) -> None:
        """Follow the firmware's own hook relay.

        The supervisor drives the modeled relay through port 0x10 bit 0x01, and
        `CourierPanel` decodes it. Taking the hook from there rather than from
        a parsed `ATD` is what makes the seizure the firmware's: nothing here
        decides when the line is taken, only what the line does about it.

        Which operation the seizure is depends on the line, not on this class:
        answering a ringing loop is an answer, and anything else originates.
        A leased pair has neither an exchange nor a ring, so there the role
        is the board's auto-answer strap, or the command if one named it.
        """
        if (self.exchange is None and not self.boot_rom_enabled
                and not getattr(self.line, "codec_direct", False)):
            # Without a modeled line the seizure is still the stand-in's: the
            # DAA is driven from the parsed command, and following the relay
            # as well would have the two fight over the same hook.
            return
        if self.daa is None or self.daa.off_hook == off_hook:
            return
        if not off_hook:
            self.daa.release()
            self._sync_physical_control()
            if self.exchange is not None:
                self.exchange.service(False, [], 1)
            return
        if self.exchange is not None:
            answering = self.exchange.state == "ringing"
        elif self._commanded_role is not None:
            answering = self._commanded_role == "answer"
        else:
            answering = self.auto_answer
        self.daa.seize("answer" if answering else "originate")
        self._sync_physical_control()

    def begin_dialing(self) -> None:
        if self.daa is not None:
            self.daa.begin_dialing()
        if self.sip is not None and self.dial_digits and self._sip_line is None:
            # Out-of-band dialing: the number came from the AT command rather
            # than from the line. `SipLine` places the call from the tones.
            self.sip.start_call(self.dial_digits)

    def float_runtime_bus(self) -> None:
        """Expose the all-ones reset state expected before a DSP reload."""
        self._runtime_mode = False
        self._runtime_ready = False
        self._runtime_ready_delay = 0
        # A staged monitor response may already be queued. It remains pending
        # while the bus floats and becomes visible when the host next writes
        # the runtime port block.

    def pending_runtime_message(self) -> tuple[int, int] | None:
        """Return the board-to-supervisor message currently on the bus."""
        return self._runtime_inbound[0] if self._runtime_inbound else None

    def set_completion_probe(self, active: bool) -> None:
        """Expose the floating ASIC status bus during the rate probe."""
        self._completion_probe = active

    @property
    def connected_event_queued(self) -> bool:
        """Whether the modeled ASIC has published the carrier-up edge."""
        return self._connected_event_queued

    def force_connected_event(self) -> None:
        """Publish completion for validating the DTE online contract only."""
        self._publish_connected_event(diagnostic=True)

    def _collect_dsp_messages(self) -> None:
        """Observe resident mailbox writes without duplicating the hardware latch.

        The ROM profile reads replies directly from the core's output holding
        registers and acknowledges them through PA7. Its legacy inbound queue
        is not consumed by that path; copying replies there leaks stale words.
        These counters record writes, while runtime_inbound_delivered records
        the actual CPU acknowledgement below.
        """
        if not self.boot_rom_enabled or not hasattr(self.core, "io_port_stats"):
            return
        writes = self._port_writes(HOST_WORD_CELL)
        if writes <= self._dsp_mailbox_writes:
            self._dsp_mailbox_writes = writes
            return
        self._dsp_mailbox_writes = writes
        header = self.core.io_output(HOST_TAG_CELL) & 0xFFFF
        data = self.core.io_output(HOST_WORD_CELL) & 0xFFFF
        self.dsp_originated_messages += 1
        # What the resident said, not just how often. A count cannot answer
        # "did it report the tone"; a histogram of tag:word can, by diffing a
        # run that heard a tone against one that heard silence.
        self.dsp_originated_tags[f"{header:04x}:{data:04x}"] += 1

    def _dsp_mailbox_log(self) -> list[dict[str, Any]]:
        """The DSP's sent messages, decoded from its own port writes.

        The resident's sender writes the tag to 0x5e and then the word to
        0x5f, and a tag with bit 15 set is followed by further words on 0x5f
        (`0x83eb`, `0x83ee`, `0x83f6`). Group on that boundary: a write to
        0x5e opens a message and the 0x5f writes after it are its words.
        Port 0x60 is the separate stream lane and is recorded as its own row.
        """
        if not hasattr(self.core, "mailbox_events"):
            return []
        try:
            events = self.core.mailbox_events()
        except Exception:  # a closed core answers nothing
            return []
        messages: list[dict[str, Any]] = []
        current: dict[str, Any] | None = None
        for event in events:
            port, value = event["port"], event["value"]
            if port == DSP_TAG_PORT:
                current = {
                    "tag": f"{value:04x}", "words": [],
                    "pc": f"{event['pc']:04x}", "instruction": event["instruction"],
                }
                messages.append(current)
            elif port == DSP_WORD_PORT and current is not None:
                current["words"].append(f"{value:04x}")
            elif port == DSP_STREAM_PORT:
                messages.append({
                    "stream": f"{value:04x}", "pc": f"{event['pc']:04x}",
                    "instruction": event["instruction"],
                })
        return messages

    def _queue_runtime_message(self, header: int, data: int) -> None:
        if self._audio_only:
            return
        if self.boot_rom_enabled and self.active:
            self._runtime_inbound.append((header & 0xFFFF, data & 0xFFFF))
            return
        self._runtime_inbound.append((header & 0xFFFF, data & 0xFFFF))

    def _maybe_start_asic_call_engine(self) -> None:
        """Acknowledge a held call start once the line detector is ready."""
        if self._audio_only:
            return
        if (
            self.asic_registers.get(0x82) != 0x00A0
            or self._call_overlay is None
            or self.daa is None
            or not self.daa.detector_qualified
        ):
            return
        if (
            self.exchange is not None
            and self.daa.operation in ("originate", "dialing")
            and not self.exchange.connected
        ):
            # With a modeled line there is a call to wait for. The datapump
            # starts when the exchange has put the two ends through, not when
            # the line detector debounces - otherwise the modem answers its
            # own seizure with V.8 and never dials.
            return
        # The supervisor publishes 0xa0 (held and line-enabled).  The ASIC
        # owns the later release to 0x60; it can occur after the detector's
        # debounce rather than on the same host write.
        self.asic_registers[0x82] = 0x0060
        if not self._asic_call_engine_started:
            self._asic_call_engine_started = True
            self._v8_armed = True
            if hasattr(self.core, "trace_data_writes"):
                # Keep only writes to the suspected rate/status handoff.
                self.core.trace_data_writes(True)
                self._rate_trace_enabled = True
            self._call_resume_pending = True
            self._queue_runtime_message(0x0002, 0x0000)
            self._queue_runtime_message(0x0003, 0x0000)

    def _advance_asic_call_phase(self) -> None:
        """Release the ASIC from start-strobe into its running phase."""
        if (
            self._asic_call_engine_started
            and self._call_overlay_active
            and self.asic_registers.get(0x82) == 0x0060
        ):
            # Firmware analysis recovered 0x60 as the start-strobe and 0x20
            # as the enabled/running state.  The intermediate edge is owned
            # by the ASIC, not emitted by the 80186 supervisor.
            self.asic_registers[0x82] = 0x0020

    def _observe_asic_command(self, header: int, data: int) -> None:
        """Apply the recovered board-command register protocol.

        Registers 0x13..0x1f form the call-engine setup block. The firmware
        finishes each block by taking register 0x1f from zero to bit 15 set.
        Treat that edge as commit/start. The supervisor's receive table maps
        ASIC replies 0x02 and 0x03 to its two coprocessor-ready latches, so a
        real command engine reports both after accepting the first commit.
        """
        if not (0x13 <= header <= 0x1F or 0x7D <= header <= 0x84):
            return
        previous = self.asic_registers.get(header, 0)
        self.asic_registers[header] = data
        self.asic_writes[header] += 1
        if self.is3453:
            # The 2.3.x resident translates 7d/82/83 to Si3034 registers
            # 16/17/18, and 84 carries a raw serial control. In particular,
            # 82 bit 6 is manual calibration, not the older ASIC start
            # strobe. The DSP owns these commands and their replies.
            return
        self._observe_dial_tone(header, data)
        if self._audio_only:
            # Observe host commands, but let the DSP execute their handlers.
            # No host-side register publication or forced overlay entry.
            return
        if (
            header == 0x82
            and data == 0x00A0
        ):
            self._maybe_start_asic_call_engine()
            return
        if header == 0x82 and data & 0x40 and not self._asic_call_engine_started:
            # The ASIC acknowledges the 0x82 start strobe before the
            # supervisor publishes the C50 register block.  The firmware
            # waits for these two ready latches between that strobe and the
            # 0x13..0x1f/BMAR transaction; delaying them until BMAR commit
            # deadlocks the real call sequence.
            self._asic_call_engine_started = True
            self._queue_runtime_message(0x0002, 0x0000)
            self._queue_runtime_message(0x0003, 0x0000)
        if header != 0x1F or previous != 0 or data == 0:
            return
        # main211 normally publishes BMAR as wire value 0x8000.  On the
        # command path exercised by this image, a board-status word can occupy
        # that final queue slot and the observed nonzero value is 0x443f.
        # The ASIC owns the publication boundary, so accept the first
        # nonzero BMAR word only when the complete preceding register block is
        # present; never treat an isolated status word as a call start.
        if not all(
            register in self.asic_registers
            for register in (0x13, 0x15, 0x16, 0x19, 0x1A, 0x1B)
        ):
            return
        self._asic_commit_edges += 1
        # These are C50 register lanes, but publishing them asynchronously
        # corrupts a running datapump. The deferred overlay commit snapshots
        # the complete block at the recovered ASIC service slot below.
        self._asic_dsp_register_commits += 1
        if not self._v8_armed and self.exchange is not None:
            # The firmware published this block itself, after dialing on its
            # own. The commit is the call boundary; there are no digits to
            # supply, because the digits already went out over the line.
            self._v8_armed = True
            self._call_resume_pending = True
        elif not self._v8_armed and self.dial_digits:
            self._v8_armed = True
            # The command commit is the real call boundary on main211; it does
            # not perform the second bootstrap older notes expected.
            self._call_resume_pending = True
        elif (
            not self._v8_armed
            and self.daa is not None
            and self.daa.operation == "answer"
        ):
            self._v8_armed = True
            self._call_resume_pending = True

    def _observe_dial_tone(self, header: int, data: int) -> None:
        """Play what the supervisor's dialer just asked the board to play.

        The ASIC owns the tone generator, and its firmware is not in this
        image, so the board half of the dial is modeled here. Everything
        before it is the supervisor's: the number came from the dial string it
        parsed, the digit from its own encoder, and the moment from its own
        tone and interdigit timers.

        Each digit goes out as a small block - `0x16:0000`, then the tone
        generator's three constant lanes, with `0x13` carrying the keypad
        index - and `0x16:0000` again when the tone ends.

        Nothing here plays it. The tone generator is the ASIC's, and this only
        records what the supervisor asked for, so a run can be compared
        against what the C50 actually put on the line.
        """
        if self.exchange is None or self.daa is None:
            return
        if (header, data) == DIAL_SILENCE:
            self._dial_tone_digit = None
            return
        if header != DIAL_TONE_TAG:
            return
        if not self.daa.off_hook or self.exchange.connected:
            return
        index = data & 0xFF
        if index < len(DIAL_TONE_DIGITS):
            self._dial_tone_digit = DIAL_TONE_DIGITS[index]
            self._dial_digits_commanded += self._dial_tone_digit

    def _deliver_host_message(self, header: int, data: int) -> bool:
        """Hand a mailbox message to the DSP the way the ASIC does.

        Writing the two cells and raising bit 15 is the whole of the board's
        write path: the dispatcher polls for that bit, and its own handler
        clears it by acknowledging with bit 0. Nothing here chooses a handler -
        the tag does, through the DSP's table.
        """
        core = self.core
        if not self.active or not hasattr(core, "set_data") or not hasattr(core, "data"):
            return False
        self._write_host_cell(HOST_TAG_CELL, header & 0xFFFF)
        self._write_host_cell(HOST_WORD_CELL, data & 0xFFFF)
        self._write_host_cell(
            HOST_STATUS_CELL, self._read_host_cell(HOST_STATUS_CELL)
            | HOST_MESSAGE_PENDING
        )
        self.host_messages_delivered += 1
        return True

    def _write_host_cell(self, cell: int, value: int) -> None:
        """Write every view of one host-window register.

        The I/O view is the one that matters, and it was the one missing. The
        302 helper at 0x23f0 is `lacc * / lamm * / ret`, and `lamm` masks the
        address to 0x7f and reads it as a memory-mapped register - which for
        0x50-0x5f this core resolves through the I/O ports, not through the
        data array. So a delivery written only with `set_data` landed in a cell
        nothing reads: the `lacc` half loads it and the `lamm` half immediately
        overwrites the accumulator with the register. Both data views are still
        written, for any reader that takes the `lacc` value.

        Not under the ROM protocol: there PA7 and the tag and word registers
        are ASIC ports only, as `_read_host_cell` already reads them, and data
        0xff50-0xff5f is the resident's own DSP-to-host ring (`lar ar0, #ff60`
        at 83b3 and 83cb). The mirror write put PA7's 0002 over a queued `8020`
        header, so a 0020:0005 quality report reached the host as tag 0005 -
        carrier lost - and the MNP link cleared down.
        """
        core = self.core
        if self.boot_rom_enabled and hasattr(core, "set_io"):
            core.set_io(cell, value & 0xFFFF)
            return
        core.set_data(cell, value & 0xFFFF)
        core.set_data(HOST_MIRROR | cell, value & 0xFFFF)
        if hasattr(core, "set_io"):
            core.set_io(cell, value & 0xFFFF)

    def _read_host_cell(self, cell: int) -> int:
        """Read whichever view the running build has been writing."""
        core = self.core
        if self.boot_rom_enabled:
            # PA7 is one ASIC latch. OR-ing in an old software mirror can
            # resurrect a bit the DSP has already acknowledged.
            return core.io(cell) & 0xFFFF
        low = core.data(cell) & 0xFFFF
        high = core.data(HOST_MIRROR | cell) & 0xFFFF
        port = core.io(cell) & 0xFFFF if hasattr(core, "io") else 0
        return low | high | port

    def _present_to_dsp(self, bits: int) -> None:
        """Raise a ready flag in PA7 and ring the doorbell that goes with it.

        The two are one event on the board. PA7 is an ASIC latch, and the
        chip that sets a bit in it is the chip whose pin 109 is wired to the
        DSP's INT2. Setting the flag without asserting the pin left the DSP
        to find the work only when something else happened to end its IDLE -
        the codec frame or the timer - so a transfer advanced at the frame
        rate rather than when the host actually had a group ready.

        The flag is what the firmware reads; the pin ends the IDLE. In the
        resident's wake-only mode `@61` holds the bare `rete` at 0x819d, so an
        edge with nothing behind it costs a push and a pop and changes
        nothing.

        Open: the routine at 0x8245 re-points `@61` at 0x81bb, which turns
        every INT2 edge into a polyphase DAC slot off the ASIC's phase word at
        `@52`. In that mode an extra edge is not free. Whether the board really
        rings the same pin for the mailbox while the DAC mode is selected, or
        the ASIC withholds it, is not established - only that pin 109 reaches
        DSP INT2 and that the firmware gives that line both meanings.
        """
        core = self.core
        if not hasattr(core, "set_io"):
            return
        core.set_io(0x57, core.io(0x57) | bits)
        if hasattr(core, "interrupt"):
            core.interrupt(DSP_HOST_DOORBELL_IRQ)

    def _dsp_status(self) -> int:
        core = self.core
        if not self.active or not hasattr(core, "data"):
            return 0
        return self._read_host_cell(HOST_STATUS_CELL)

    def _set_dsp_status(self, set_bits: int = 0, clear_bits: int = 0) -> None:
        """Acknowledge, the way the board does - the CPU's ack resumes the DSP."""
        core = self.core
        if not self.active or not hasattr(core, "set_data"):
            return
        status = self._read_host_cell(HOST_STATUS_CELL)
        self._write_host_cell(HOST_STATUS_CELL, status & ~clear_bits | set_bits)

    def _clear_dsp_status(self, bits: int) -> None:
        self._set_dsp_status(clear_bits=bits)

    def _dsp_completion_status(self) -> int:
        status = self._dsp_status()
        # PA7 bits 1/2 mean room to send to the DSP; the CPU sees pending
        # words with the opposite polarity. Bit 0 is CPU room to send.
        return status ^ 0x0006 if self.boot_rom_enabled else status

    def _dsp_port_half(self, port: int, high: bool) -> int:
        word = (self.core.io_output(port) if self.boot_rom_enabled
                else self.core.io(port)) & 0xFFFF
        return (word >> 8) & 0xFF if high else word & 0xFF

    def _overlay_rows(self):
        """The ROM's own overlay table, or nothing for images without one."""
        rows = getattr(self.image, "dsp_overlays", ())
        return rows if isinstance(rows, tuple) else ()

    def _overlay_payload(self, overlay) -> bytes:
        data = getattr(self.image, "data", b"")
        return bytes(data[overlay.offset:overlay.end])

    def _accumulate_overlay(self, half: bytes, *, group_committed: bool) -> None:
        """Collect and verify a mid-call overlay transferred by the C51.

        Which overlay this is comes from matching the opening bytes against the
        ROM's overlay table, not from any state the bridge invents: the table
        supplies both the payload and the C50 address it loads at.
        """
        self.transfer_commands += 1
        self._overlay_buffer.extend(half)
        if self._overlay_target is None:
            if len(self._overlay_buffer) < 8:
                return
            head = bytes(self._overlay_buffer[:8])
            if len(self.overlay_heads) < 6:
                self.overlay_heads.append(head.hex())
            for overlay in self._overlay_rows():
                if (overlay.entry_word
                        and self._overlay_payload(overlay)[:8] == head):
                    self._overlay_target = overlay
                    break
            else:
                # Not a payload this ROM's table knows. Drop it rather than
                # publish something unidentified into program space.
                self._overlay_buffer = bytearray()
                self._overlay_groups = []
                return
        target = self._overlay_target
        # A payload may end after the first two words of its padded final
        # block. Do not verify it until strobe 2 has made the C51 install the
        # whole four-word ASIC group.
        if len(self._overlay_buffer) < target.length or not group_committed:
            return
        image = bytes(self._overlay_buffer[:target.length])
        self.overlay_match = image == self._overlay_payload(target)
        self.overlay_id = target.index
        if self.overlay_match:
            # The bytes have already reached program RAM through the resident
            # loader's BLDP instructions.  Reading them back here verifies the
            # modeled transport; it must never be the operation that publishes
            # the overlay.
            #
            # Read each group back from the destination the loader used
            # rather than from one run at the entry word, because nothing here
            # gets to assume the base.
            #
            # A group landing below C51_MASK_ROM_WORDS is counted unreadable
            # rather than failed: program 0000 is the C51's on-chip mask ROM
            # in microcomputer mode, which ignores writes, and this part boots
            # that way - MP/MC reads 0 on the real board and PMST stays 0000
            # throughout the download, with SARAM starting at program 2000
            # (courier_emu/dsp_probe, measured on the 2806 board).
            #
            # That used to happen, for the first 76 words of every overlay,
            # and was recorded here as the transfer's header arriving before
            # the supervisor re-pointed ff62. It was neither: the words were
            # racing the tag-02 mailbox message that carries the destination,
            # because the start strobe asserted the port-0x1e ready bit the
            # supervisor polls for exactly that. With that bit modeled, this
            # count is 0 and the whole payload lands at the table's address.
            verified = 0
            unreadable = 0
            for base, words in self._overlay_groups:
                if base < C51_MASK_ROM_WORDS:
                    unreadable += 4
                    continue
                installed = b"".join(
                    self.core.program(base + index).to_bytes(2, "little")
                    for index in range(4)
                )
                if installed != words:
                    self.overlay_match = False
                    break
                verified += 4
            else:
                self.overlay_words_verified += verified
                self.overlay_words_unreadable += unreadable
        if self.overlay_match:
            self.overlay_downloads += 1
        self._overlay_buffer = bytearray()
        self._overlay_groups = []
        self._overlay_target = None

    def _drain_native_boot(self) -> None:
        """Replay the boot strobes the native port model served.

        Each is the command-port branch of `write` for a window strobe while
        the mask-ROM loader is armed: the native side has run
        `_commit_rom_group`; the bootstrap bookkeeping runs here. It never
        serves the strobe that completes the bootstrap, so none of these
        activates the program.
        """
        native = self._native_boot
        if native is None or not native.boot_pending():
            return
        events, error = native.take_boot()
        for strobe, failed, window in events:
            if failed:
                raise RuntimeError(error or f"C51 ROM loader did not acknowledge strobe {strobe}")
            self.boot_strobes_native += 1
            self.transfer_commands += 1
            self.bootstrap.extend(window)
        if error:
            raise RuntimeError(error)

    def _drain_native_overlay(self) -> None:
        """Replay the half-block strobes the native port model served.

        Each is what the DSP_COMMAND_PORT branch of `write` would have done
        with it: the native side has already committed the group to the C51
        loader (`_commit_overlay_group`'s DSP work) and kept the status byte;
        the bookkeeping - the half count, the committed groups and
        `_accumulate_overlay`'s identification and read-back - runs here, in
        the same order, before anything else looks at it.
        """
        native = self._native_overlay
        if native is None or not native.overlay_pending():
            return
        events, status, error = native.take_overlay()
        self._overlay_status = status
        for strobe, base, half, block in events:
            self._overlay_halves_since_start += 1
            self.overlay_strobes_native += 1
            if strobe == 2:
                if base is None:
                    # The commit failed: `_commit_overlay_group` raises here,
                    # before the half is accumulated.
                    raise RuntimeError(error or "native overlay commit failed")
                self._overlay_groups.append((base, block))
            self._accumulate_overlay(half, group_committed=strobe == 2)
        if error:
            raise RuntimeError(error)

    def _commit_overlay_group(self, block: bytes) -> None:
        """Expose four words to the resident loader and await its real ACK."""
        if len(block) != 8:
            raise ValueError("overlay ASIC block must contain four words")
        def present(words: bytes) -> None:
            for index in range(4):
                first = index * 2
                self.core.set_io(0x58 + index,
                                 words[first] | (words[first + 1] << 8))
            # Bit 9 is the ASIC's four-word-ready event. The resident clears
            # it by writing 0300 only after all four BLDP operations have
            # completed.
            self._present_to_dsp(0x0200)

        def settle(base: int) -> bool:
            """Step the resident until it has taken the four words from `base`."""
            target = (base + 4) & 0xFFFF
            step_until = getattr(self.core, "step_until_data", None)
            if step_until is not None:
                reached = step_until(0xFF62, target, 20_000)
            else:
                reached = False
                for _ in range(20_000):
                    self.core.step(1)
                    if self.core.data(0xFF62) == target:
                        reached = True
                        break
            if reached:
                # ff62 is written in the branch delay slot just before the
                # loader returns to its idle/poll loop. Do not advertise
                # the next bank yet: an idle-path 0300 write in that short
                # tail can otherwise clear a newly raised 0200 before it is
                # consumed. The caller may have interrupted ordinary
                # resident work and need not return to an IDLE instruction
                # immediately. A small tail is enough to retire the branch,
                # INTR and status poll; the next 0200 event is raised only
                # after it has elapsed.
                self.core.step(32)
                self._overlay_groups.append((base, bytes(block)))
                return True
            return False

        # The idle/status paths also write 0300 to this latch. The loader alone
        # advances ff62 after its four BLDPs, which is stronger (and portable
        # across resident revisions) than accepting any status write as the
        # acknowledgement.
        destination = self.core.data(0xFF62)
        present(block)
        self._overlay_status &= ~0x02
        if settle(destination):
            self._overlay_status |= 0x02
            return
        # ff62 is also the supervisor's download-destination register: mailbox
        # command 02 writes it (`dsp_mailbox.HOST_WRITE_CELLS`). At a section
        # boundary the resident leaves this poll loop through its `retc ntc`
        # gate and the supervisor re-points the pointer, so the ready event
        # raised against the old base is never taken. Once the resident has
        # settled on the new base, present the same four words again there and
        # count the acknowledgement from it.
        repointed = self.core.data(0xFF62)
        if repointed != destination:
            present(block)
            if settle(repointed):
                self._overlay_status |= 0x02
                return
        state = self.core.state()
        raise RuntimeError(
            "C51 resident loader did not acknowledge overlay block: "
            f"pc={state['pc']:04x}, destination={destination:04x}, "
            f"ff62={self.core.data(0xFF62):04x}, "
            f"pa7={self.core.io(0x57):04x}, "
            f"imr={self.core.register(0x04):04x}, "
            f"ifr={self.core.register(0x06):04x}"
        )

    def _answer_runtime_request(self, header: int, _data: int) -> None:
        """Answer a poll the supervisor's countdown chain has just sent.

        Only the line detector is answered. Its request is the one the chain
        repeats while a line operation is open, and answering it lets the
        firmware count its own five hits instead of having the count written
        underneath it.
        """
        tag = header & 0xFF
        if tag == DETECTOR_TAG and self.daa is not None:
            level = DETECTOR_PRESENT_LEVEL if self.daa.detector_present else 0
            self._queue_runtime_message(DETECTOR_TAG, level)
            self.detector_replies += 1
        elif tag == 0x54 and self.active:
            # 0x6fddd/0x6fe2b poll the call-side ASIC with tag 0x54; the
            # receive callback consumes the reply by sampling ports 5e/5c.
            self._queue_runtime_message(0x0054, 0x0000)

    def _publish_connected_event(self, *, diagnostic: bool = False) -> None:
        if self._audio_only:
            return
        if not diagnostic and not self.legacy_carrier_fallback:
            return
        if self._connected_event_queued:
            return
        # The supervisor floats the runtime window during the call-time DSP
        # reload.  A real ASIC reasserts its ready latch when it publishes the
        # datapump-up event; make that edge visible before queuing the reply.
        self._runtime_mode = True
        self._runtime_ready = True
        # At the same completion boundary the working C50 exposes the CPU
        # ports 5e=22 and 5c=9e. Those are the 80186's two halves of one
        # 16-bit word, and the answer-side firmware reads them; leaving the
        # latch at reset zero makes the valid connected event fail.
        #
        # This used to be published with `set_io(0x5E, 0x229E)`, which writes
        # the *DSP's* register 0x5e - the tag. CPU 0x5c/0x5e are the word, and
        # the word is DSP register 0x5f, so that put the value one register
        # too low and, worse, overwrote a tag the C50 may have placed there
        # and be waiting for the CPU to read. The read side compensated by
        # reading 0x5e back, so the two agreed and the value came out right.
        # Hold it on the bridge instead: it is an ASIC latch the harness
        # stands in for, not a C50 register, and it has no business in the
        # part's own address space.
        self._status_latch = 0x229E
        self._queue_runtime_message(0x0009, 0x0000)
        # The active runtime table carries status completion under 0x44;
        # 0x4d is only present in the fallback table used during bring-up.
        self._queue_runtime_message(0x0044, 0x0001)
        # Keep the fallback status edge available as well: the resident
        # supervisor consumes it after the active table has latched 0x44.
        self._queue_runtime_message(0x004D, 0x0001)
        if self._call_overlay_active or self._call_resume_pending:
            self._queue_runtime_message(0x001D, 0x0000)
        self._connected_event_queued = True
        self._carrier_source = "forced-diagnostic" if diagnostic else "legacy-host-fallback"

    def _set_scheduling_batch(self, batch: int, reason: str) -> None:
        if self.batch == batch:
            return
        self._scheduling_batch_changes.append({
            'instructions': self._instructions, 'old': self.batch,
            'new': batch, 'reason': reason,
        })
        del self._scheduling_batch_changes[:-32]
        self.batch = batch

    def _record_runtime_message(self, words: tuple[int, int], pc: int | None) -> None:
        self.runtime_words_queued += len(words)
        message = f"{words[0]:04x}:{words[1]:04x}"
        self.runtime_messages.append(message)
        self.runtime_message_counts[message] += 1
        self.runtime_message_first_seen.setdefault(message, self._instructions)
        self._observe_asic_command(*words)
        if (words[0] == 0x000A and self.boot_rom_enabled
                and self._sip_line is not None and self.batch > 1024):
            # The resident's receive-mode command enables byte delivery to
            # the six ASIC banks. A 4096-instruction SIP training batch can
            # publish multiple XF edges and more than six V.90 data bytes
            # before the CPU gets to ACK any of them. Polling IRQs every 64
            # instructions cannot recover edges the DSP has not run yet.
            # Bound coupling latency once streaming starts; retain the coarse
            # training path's real-time headroom. Carry all accumulated clock
            # credits unchanged: neither processor's clock rate is altered.
            self._set_scheduling_batch(1024, 'sip-receive-mode')
        if pc is not None:
            self.runtime_message_first_pc.setdefault(message, f"{pc:05x}")

    def handles(self, port: int) -> bool:
        return (
            port in (0x1C, DSP_COMMAND_PORT, self.transfer.command_port,
                     *DSP_RUNTIME_PORTS)
            or port in self._lanes
        )

    def write(self, port: int, size: int, value: int, pc: int | None = None) -> None:
        if self._native_boot is not None:
            self._drain_native_boot()
        if self._native_overlay is not None:
            self._drain_native_overlay()
        if getattr(self, "board3453", None) is not None:
            self.board3453.write(port, size, value, pc)
            return
        if (
            port in DSP_RUNTIME_PORTS
            and size == 1
            # Under the ROM's protocol these ports carry the upper transfer
            # window until the program is in, and the mailbox only after.
            and not (self.transfer.mailbox_shares_window and not self.active)
        ):
            self._runtime_mode = True
            if port == 0x58:
                self._runtime_header = (self._runtime_header & 0xFF00) | (value & 0xFF)
            elif port == 0x5A:
                self._runtime_header = (self._runtime_header & 0x00FF) | ((value & 0xFF) << 8)
            elif port == 0x5C:
                self._runtime_data = (self._runtime_data & 0xFF00) | (value & 0xFF)
            else:
                self._runtime_data = (self._runtime_data & 0x00FF) | ((value & 0xFF) << 8)
                if self.active:
                    words = (self._runtime_header, self._runtime_data)
                    if not self.boot_rom_enabled:
                        self._record_runtime_message(words, pc)
                        self._deliver_host_message(*words)
                        self._answer_runtime_request(*words)
                    else:
                        # The ROM protocol commits with 0x1c bit 0, and the
                        # latches are read then, not here: the supervisor's
                        # one-word sender (93a02) writes the word before the
                        # tag, so a pair taken at this write carries the
                        # previous message's tag - 0a01 arrived as 0057:0001.
                        self._runtime_pending = words
            return
        if self.asic_transparent and self._runtime_mode and size == 1:
            self._mirror_port(port, value)
        if (
            port in (self.transfer.command_port, LANE_RX_ACK_PORT)
            and size == 1
            and self._lanes_live()
        ):
            bits = value & LANE_MASK
            if port == self.transfer.command_port:
                for bank in range(LANE_BANKS):
                    if bits & (1 << bank):
                        self.core.set_io(LANE_DSP_FIRST + bank, self._lane_word(bank))
            else:
                bits <<= 8
            self.core.set_io(LANE_DSP_STATUS, self.core.io(LANE_DSP_STATUS) | bits)
            return
        if port == 0x1C:
            if (
                self.transfer.checksum_strobe is not None
                and not self.active
                and size == 1
                and (value & 0xFF) == ENTRY_REQUEST_COMPLETE
            ):
                # A ROM's supervisor sets its transfer window up before it
                # requests the entry, and that setup goes through the same
                # window and strobes as the program does - eight 0083 words on
                # the captured board. The entry request ends here, so whatever
                # the window carried before it was configuration, not program.
                if len(self.bootstrap) <= 64:
                    self.bootstrap.clear()
            if self._runtime_mode:
                if self.boot_rom_enabled:
                    if value & 1 and self._runtime_pending is not None:
                        # One delivery per assembled message: a repeated
                        # acknowledgement must not re-send the last one.
                        words = (self._runtime_header, self._runtime_data)
                        self._record_runtime_message(words, pc)
                        self._deliver_host_message(*words)
                        self._answer_runtime_request(*words)
                        self._runtime_pending = None
                    if value & 2:
                        if self._runtime_inbound and self._runtime_inbound_seen:
                            header, data = self._runtime_inbound.popleft()
                            self._runtime_inbound_delivered[f"{header:04x}:{data:04x}"] += 1
                            self._runtime_inbound_seen = False
                        elif self._dsp_completion_status() & DSP_SEND_COMPLETE:
                            # The bridge's queue owns the data lanes while it
                            # stands, so an acknowledgement with nothing left
                            # in it is an acknowledgement of the C50's own
                            # word. `_set_dsp_status` below returns PA7 bit 1,
                            # which is what releases the sender's wait.
                            self.dsp_messages_taken += 1
                    if value & 4:
                        self.dsp_stream_acks += 1
                    self._set_dsp_status(set_bits=value & 6)
                    return
                if not (value & 1):
                    self._runtime_ready = False
                    self._runtime_ready_delay = self.batch
                if value & DSP_STREAM_READY:
                    # One acknowledgement, one word: take bit 2 down and raise
                    # the bit the resume poll at 0x8462 is waiting on.
                    self._set_dsp_status(DSP_STREAM_RESUME, DSP_STREAM_READY)
                    self.dsp_stream_acks += 1
                if value & 2 and self._dsp_completion_status() & DSP_SEND_COMPLETE:
                    self._clear_dsp_status(DSP_SEND_COMPLETE)
                    self.dsp_messages_taken += 1
                if (
                    not (value & 2)
                    and self._runtime_inbound
                    and self._runtime_inbound_seen
                ):
                    header, data = self._runtime_inbound.popleft()
                    self._runtime_inbound_delivered[f"{header:04x}:{data:04x}"] += 1
                    self._runtime_inbound_seen = False
            return
        placement = self._lanes.get(port)
        if placement is not None:
            strobe, lane = placement
            self._windows[strobe][lane] = value & 0xFF
            return
        if (
            port == DSP_COMMAND_PORT
            and size == 1
            and self.transfer.command_port != DSP_COMMAND_PORT
        ):
            # Two transfer routines share the eight data ports but not the
            # handshake: the resident downloader acknowledges one block on
            # 0x18, the overlay loader one half-block on 0x1e, `1` then `2`
            # (docs/dsp-overlays.md). Only the first was recognised here, so a
            # mid-call overlay pushed its payload through the same windows and
            # nothing ever committed them.
            strobe = value & 0xFF
            if strobe == self.transfer_start_command and self._overlay_halves_since_start:
                # The same value brackets a transfer at both ends. The loader
                # starts one with `out 1e, 4` at 0x8e603 and ends it with the
                # identical `out 1e, 4` at 0x8e702, one instruction before it
                # returns, so the value alone cannot say which this is. Only
                # the start is followed by the tag-02 destination; treating the
                # closing strobe as another start re-armed the wait below for a
                # destination the supervisor was never going to send, and the
                # port-0x1e ready bit stayed low for the rest of the run.
                #
                # Position tells them apart: a transfer's half-block strobes
                # all fall between the two, so a `4` with halves behind it is
                # the closing one. An abort leaves the loader at 0x8e707
                # before any half has gone out, which reads as a start again,
                # the way the next real one does.
                self._overlay_halves_since_start = 0
                return
            if strobe == self.transfer_start_command:
                self._overlay_target = None
                self._overlay_buffer = bytearray()
                self._overlay_groups = []
                # The supervisor does not send the destination through these
                # ports: the row's third word goes out as mailbox tag 02,
                # which the DSP's dispatcher stores to ff62 (the cell the C51
                # loader at 811b reads as its program pointer). That send is a
                # ring-buffer enqueue at [0x029c], drained later, so the
                # destination reaches the DSP well after this strobe. The
                # supervisor's own `in 1e / and 4 / cmp 4` poll below is what
                # waits for it. Asserting bit 2 here answered that poll before
                # ff62 had been written, and the groups that went out first
                # were BLDP'd to program 0000 - the C51's mask ROM, which
                # ignores writes - displacing the whole overlay by however
                # many words raced the mailbox.
                self._overlay_status = 0x07 & ~0x04
                self._overlay_destination_pending = True
                self._overlay_destination_mark = self.core.data(0xFF62)
                self._overlay_destination_write_mark = self.core.data_write_count(0xFF62)
            elif self.active and strobe in self._windows:
                self._overlay_halves_since_start += 1
                # Measured framing: each acknowledgement commits four bytes -
                # a half-block - into alternating halves of the first window,
                # `1` taking lanes 0-3 and `2` lanes 4-7. Both halves live in
                # the same window; the second strobe does not select 0x50 here
                # the way the resident downloader's does.
                window = self._windows[self.transfer.first_strobe]
                half = bytes(window[0:4] if strobe == self.transfer.first_strobe
                             else window[4:8])
                if strobe == 2 and self.boot_rom_enabled:
                    self._commit_overlay_group(bytes(window))
                self._accumulate_overlay(half, group_committed=strobe == 2)
            return
        if port != self.transfer.command_port or size != 1:
            return
        strobe = value & 0xFF
        if (
            self.transfer.checksum_strobe is not None
            and strobe == self.transfer.checksum_strobe
        ):
            # The ASIC accepts the supervisor's transfer and serializes its
            # destination, length and program for the DSP's mask-ROM loader.
            self.checksum_submits += 1
            if self.boot_rom_enabled and self._rom_loader_armed():
                self._commit_rom_group(strobe)
                self._configure_frame_interrupt()
                # A later ROM self-test resets the C51 but deliberately keeps
                # external program SRAM, then issues only the checksum strobe
                # to validate and re-enter that resident. The C51 wrote the
                # acknowledgement above; make the retained resident schedulable
                # so it can execute the following branch to its saved entry.
                if self.bootstraps:
                    self.active = True
                self.launched = True
            elif self.active and not self.launched and hasattr(self.core, "set_pc"):
                self.core.set_pc(self.entry_word)
                self.launched = True
            return
        if strobe not in self._windows:
            return
        window = self._windows[strobe]
        if self.boot_rom_enabled and self._rom_loader_armed():
            self._commit_rom_group(strobe)
        if (
            strobe == self.transfer.first_strobe
            and self.active
            and not self.boot_rom_enabled
            and bytes(window) == self.expected_bootstrap[:8]
        ):
            # The supervisor re-enters its DSP download routine for a line
            # operation. Recognize the program's first transfer window; port
            # 0x1c also carries ordinary handshakes and is not a reset signal
            # by itself.
            self._sync_physical_control(resetting=True)
            self._dump_register_trace()
            self.core.close()
            self.core = NativeC5x(self.image)
            # The trace settings belong to the core that is gone.
            self._arm_core_traces()
            self._rx_cushion_rate = None
            # Output cursors index this core's arrays, which restart at zero.
            self._exchange_tx_index = 0
            self._line_tx_index = 0
            self._line_codec_last = 0
            self._audio_codec_frames = 0
            self._codec_handed_peak = 0
            self._codec_handed_at = 0
            self._core_rebuilt_at = self._instructions
            # A fresh core has an open hybrid; re-apply on the next service.
            self._hybrid_return_applied = None
            # The line does not stop while the DSP resets. Re-present what the
            # codec had already clocked out to the core that is gone, because
            # on the board those words were never the DSP's to lose - they were
            # in the AC01 and on its serial link, outside the part being reset.
            # Without this the dial tone the supervisor is waiting for is
            # discarded 31 ms after it arrives, and every later frame with it.
            if self._codec_in_flight and hasattr(self.core, "queue_codec_rx"):
                self._codec_replayed = len(self._codec_in_flight)
                if self._clocked_line_input():
                    self.core.queue_line_rx(list(self._codec_in_flight))
                else:
                    self.core.queue_codec_rx(list(self._codec_in_flight))
            self._configure_boot_rom()
            self._configure_frame_interrupt()
            self._call_overlay_active = False
            self._call_resume_pending = self._v8_armed
            self.bootstrap = bytearray(window)
            self.bootstrap_match = None
            self.active = False
            # A fresh core starts at its reset address again, so the entry the
            # boot ROM would jump to has to be reapplied to this download.
            self.launched = False
            self._runtime_mode = False
            self._runtime_ready = False
            self._runtime_ready_delay = 0
            self._x86_ticks = 0
            self._sip_tx_index = 0
            self.transfer_commands += 1
            return
        if not self.active:
            self.transfer_commands += 1
            self.bootstrap.extend(window)
            if len(self.bootstrap) >= self.bootstrap_target_size:
                self.bootstrap_match = (
                    self.bootstrap[:self.bootstrap_target_size]
                    == self.expected_bootstrap[:self.bootstrap_target_size]
                )
                self._last_bootstrap_bytes = len(self.bootstrap)
                self._last_bootstrap_match = self.bootstrap_match
                self.active = True
                self.bootstraps += 1
                # A modelled codec reports itself at power up, so the mailbox
                # has to carry traffic from the first download rather than
                # from the dial/answer boundary.
                self._runtime_mode = self.bootstraps >= 2 or self.codec is not None
                self._runtime_ready = self._runtime_mode
                if self.codec is not None and self.bootstraps == 1:
                    # The DAA identity is a power-up report, not a call event.
                    # Without it [0x287] stays zero, which is the value the
                    # firmware's own self-test calls invalid.
                    self._queue_runtime_message(
                        DAA_IDENTITY_TAG, self.codec.codec.revision
                    )
                if self.bootstraps >= 2 and not self._asic_call_engine_started:
                    # Compatibility for images that really do redownload at
                    # the call boundary. Normal main211 calls instead receive
                    # these ready reports when the 0x1f commit edge is seen.
                    self._queue_runtime_message(0x0002, 0x0000)
                    self._queue_runtime_message(0x0003, 0x0000)
                self._publish_window()
                # A line operation can request the datapump before the
                # supervisor performs its call-time redownload. Let the new
                # C50 execute its startup before reapplying that call.
                self._call_resume_pending = self._v8_armed
                # Feed a supplied ASIC line recording only after the
                # supervisor's second bootstrap, the dial/answer boundary.
                if self.bootstraps >= 2 and self.rx_samples and not self._rx_samples_queued:
                    self.core.queue_serial_rx(self.rx_samples)
                    if self._call_overlay_active and hasattr(self.core, "queue_codec_rx"):
                        self._queue_line_audio(self.rx_samples)
                        self._rx_samples_codec_queued = True
                    self._rx_samples_queued = True
                if (
                    self.bootstraps >= 2
                    and self.dial_digits
                    and self.daa is not None
                    and self.daa.operation == "originate"
                    and self.daa.dial_tone_qualified
                    and (
                        self._asic_call_engine_started
                        or self._call_overlay is None
                    )
                ):
                    self.begin_dialing()
        else:
            self.mailbox_commands += 1
            self.mailbox_windows[self.window.hex()] += 1
            self._publish_window()

    def _run_dsp_cycles(self) -> None:
        """Run the C5x for the cycles it is owed, not a count of instructions.

        Its codec frames and timers run on cycles, and an instruction costs
        anywhere from one to dozens of them, so this is what keeps its sample
        clock on the line's. Every step costs at least a cycle (IDLE included),
        so the loop always ends.
        """
        if self._dsp_cycle_debt < 1:
            return
        step_cycles = getattr(self.core, "step_cycles", None)
        if step_cycles is not None:
            # One native call runs to the cycle target, skipping IDLE spans
            # that no modelled event can interrupt.
            ran, elapsed = step_cycles(max(1, int(self._dsp_cycle_debt)))
            self._dsp_cycle_debt -= elapsed
            if ran > 0:
                self._dsp_cpi = 0.9 * self._dsp_cpi + 0.1 * max(1.0, elapsed / ran)
            return
        state = self.core.state()
        start_cycles, start_instructions = state["cycles"], state["instructions"]
        target = start_cycles + int(self._dsp_cycle_debt)
        cycles = start_cycles
        while cycles < target:
            self.core.step(max(1, int((target - cycles) / self._dsp_cpi)))
            state = self.core.state()
            cycles = state["cycles"]
        self._dsp_cycle_debt -= cycles - start_cycles
        ran = state["instructions"] - start_instructions
        if ran > 0:
            self._dsp_cpi = 0.9 * self._dsp_cpi + 0.1 * max(1.0, (cycles - start_cycles) / ran)

    def _run_native_mailbox_service(self) -> bool:
        """Fuse the regular C5x cycle step and its immediate observations.

        Decline before stepping on an unsupported core, old native library,
        disabled ROM mailbox, or sub-cycle debt. The original path handles
        those cases (including reset/overlay bookkeeping) unchanged.
        """
        core = self.core
        if (not getattr(self, "_native_mailbox_service", False)
                or not self.boot_rom_enabled or type(core) is not NativeC5x
                or core._service_mailbox_function is None or self._dsp_cycle_debt < 1):
            return False
        previous = self._dsp_mailbox_writes
        ran, elapsed, writes, tdm_active, tag, word = core.service_step_mailbox(
            max(1, int(self._dsp_cycle_debt)), HOST_TAG_CELL, HOST_WORD_CELL, previous)
        self._dsp_cycle_debt -= elapsed
        if ran > 0:
            self._dsp_cpi = 0.9 * self._dsp_cpi + 0.1 * max(1.0, elapsed / ran)
        self._native_mailbox_services += 1
        self._dsp_mailbox_writes = writes
        if writes > previous:
            self.dsp_originated_messages += 1
            self.dsp_originated_tags[f"{tag:04x}:{word:04x}"] += 1
        if not self._call_overlay_active and tdm_active:
            self._call_overlay_active = True
        return True

    def _lanes_live(self, pc: int | None = None) -> bool:
        """Whether the transfer window is the resident's data lanes.

        Only the ROM protocol shares its window with them, and only once the
        mask-ROM loader has handed over and is no longer polling for groups.
        """
        return (
            self.boot_rom_enabled
            and not getattr(self, "is3453", False)
            and self.active
            and self.launched
            and not self._rom_loader_armed(pc)
        )

    def _lane_word(self, bank: int) -> int:
        """The word the CPU has written into one bank's pair of lane ports."""
        word = 0
        for half in (0, 1):
            strobe, lane = self._lanes[LANE_FIRST_PORT + 4 * bank + 2 * half]
            word |= self._windows[strobe][lane] << (8 * half)
        return word

    def read(self, port: int, size: int) -> int | None:
        if self._native_boot is not None:
            self._drain_native_boot()
        if self._native_overlay is not None:
            self._drain_native_overlay()
        if getattr(self, "board3453", None) is not None:
            return self.board3453.read(port, size)
        if size == 1 and (
            port in (self.transfer.command_port, LANE_RX_ACK_PORT)
            or LANE_FIRST_PORT <= port < LANE_FIRST_PORT + 4 * LANE_BANKS
        ) and self._lanes_live():
            status = self.core.io(LANE_DSP_STATUS)
            if port == self.transfer.command_port:
                return 0xC0 | (~status & LANE_MASK)
            if port == LANE_RX_ACK_PORT:
                return 0xC0 | (~(status >> 8) & LANE_MASK)
            offset = port - LANE_FIRST_PORT
            word = self.core.io_output(LANE_DSP_FIRST + offset // 4)
            return (word >> (8 if offset & 2 else 0)) & 0xFF
        if (
            port == DSP_COMMAND_PORT
            and self.transfer.command_port != DSP_COMMAND_PORT
            and self.active
        ):
            if self._overlay_destination_pending:
                destination = self.core.data(0xFF62)
                # A tag-02 write acknowledges the destination even when it
                # repeats the previous value. Value-change detection deadlocks
                # that transaction before the CPU sends its first data group.
                if self.core.data_write_count(0xFF62) != self._overlay_destination_write_mark:
                    self._overlay_destination_pending = False
                    self._overlay_status |= 0x04
                    self.overlay_destinations.append(f"{destination:04x}")
                else:
                    self.overlay_destination_waits += 1
            return self._overlay_status & ((1 << (size * 8)) - 1)
        if port == 0x1C:
            if self._completion_probe:
                return (1 << (size * 8)) - 1
            if getattr(self.image, "supervisor_offset", 0) == 0x17BB0:
                return (1 << (size * 8)) - 1
            # Bit 0 is the board's standing request for a host-to-DSP word.
            # The captured supervisor's mailbox interrupt at 0fda9 answers it
            # by writing the status back to 1c, and clears the bit first only
            # on the path that had nothing to send - so on hardware the commit
            # is the bit written back *set*, and an idle unit reads 1c as fd
            # forever because the request stands unanswered.  This model
            # commits on the 0x5e write instead and uses the bit only to pace
            # the C50's next quantum; the two agree on ordering, not polarity.
            if not self._runtime_mode:
                return (1 << (size * 8)) - 1
            if self.boot_rom_enabled:
                # Room for a host word is the inverse of the DSP's pending flag:
                # the dispatcher at 8387 clears PA7 bit 0 once it has read the
                # tag and word. Reporting room unconditionally let the
                # supervisor queue a second word over one the DSP had not yet
                # taken - 000a:0003 landed on 0057:0001 one millisecond after
                # it, and the resident never saw the 0057.
                pending = (
                    self.core.io(HOST_STATUS_CELL) & HOST_MESSAGE_PENDING
                    or self._runtime_pending is not None
                )
                status = 0 if pending else 1
                # Bit 1 is "a word is waiting", and the C50's own sender is a
                # source of one just as the bridge's queue is. Reporting only
                # the queue meant the CPU never saw the bit for a word the
                # C50 had sent, so it never read the ports and never wrote the
                # acknowledgement that returns PA7 bit 1. No DSP-originated
                # word reached the supervisor on this path, on any call.
                # (0x83d6..0x83d9 is the sender's ring-empty test, not a wait;
                # it returns at once when 0x0078 and 0x0079 agree.)
                if (
                    self._runtime_inbound
                    or self._dsp_completion_status() & DSP_SEND_COMPLETE
                ):
                    status |= 2
                # Bit 2 is a word from the stream sender at 0x849e, which
                # clears PA7 bit 2 the way 0x83d6 clears bit 1. Leaving it out
                # meant the supervisor never read 0x60/0x62 or acknowledged,
                # so every streamed reply - ATI11's tag 57, the idle page's
                # 46, ATY12's 45 - timed out and printed zeros.
                if self._dsp_completion_status() & DSP_STREAM_READY:
                    status |= 4
                return status
            status = int(self._runtime_ready) | (2 if self._runtime_inbound else 0)
            # The DSP's own two completions, reported where the CPU looks for
            # them: bit 1 for a message the sender at 0x83d6 has put on its
            # ports, bit 2 for a word from the stream sender at 0x849e.
            dsp = self._dsp_status()
            if dsp & DSP_SEND_COMPLETE:
                status |= 2
            if dsp & DSP_STREAM_READY:
                status |= 4
            return status
        if port == self.transfer.command_port:
            # The reset-time downloader polls the ASIC's resident-transfer
            # status here. Its C51 acknowledgements are consumed synchronously
            # by _commit_rom_group, so the CPU sees both holding banks free.
            # Runtime overlay status is the separate 0x1e case above and does
            # withhold its second-bank bit until the resident writes 0300.
            return (1 << (size * 8)) - 1
        if port in (0x58, 0x5A) and self._runtime_inbound:
            header, _ = self._runtime_inbound[0]
            self._runtime_inbound_seen = True
            return (header >> (8 if port == 0x5A else 0)) & 0xFF
        if port in (0x5C, 0x5E) and self._runtime_inbound:
            _, data = self._runtime_inbound[0]
            return (data >> (8 if port == 0x5E else 0)) & 0xFF
        if port in (0x58, 0x5A) and (
            self.boot_rom_enabled and self._runtime_mode
            or self._dsp_completion_status() & DSP_SEND_COMPLETE
        ):
            return self._dsp_port_half(DSP_TAG_PORT, port == 0x5A)
        if port in (0x5C, 0x5E) and (
            self.boot_rom_enabled and self._runtime_mode
            or self._dsp_completion_status() & DSP_SEND_COMPLETE
        ):
            return self._dsp_port_half(DSP_WORD_PORT, port == 0x5E)
        if port in (0x60, 0x62) and (
            self.boot_rom_enabled and self._runtime_mode
            or self._dsp_completion_status() & DSP_STREAM_READY
        ):
            return self._dsp_port_half(DSP_STREAM_PORT, port == 0x62)
        if port in (0x5C, 0x5E) and self._runtime_inbound:
            # A queued board-to-supervisor message owns the data lanes while
            # it stands. The receive handler at 0x6ad6e reads the tag from
            # 0x58/0x5a and then the word from 0x5e/0x5c, so serving the C50
            # status latch here instead handed the detector consumer 0xffff
            # for a reply the bridge had already queued.
            _, data = self._runtime_inbound[0]
            return (data >> (8 if port == 0x5E else 0)) & 0xFF
        if port in (0x5C, 0x5E) and self.active and hasattr(self.core, "io"):
            # The ASIC's own 16-bit status latch, high byte at CPU 5e and low
            # byte at CPU 5c. These are the ports the supervisor's rate/status
            # routine reads; they are not download-window lanes once the call
            # datapump owns the bus. The latch lives on the bridge because the
            # ASIC is not the C50 - see `_publish_connected_event`.
            word = self._status_latch
            return (word >> (8 if port == 0x5E else 0)) & 0xFF
        if port in DSP_RUNTIME_PORTS and self._runtime_inbound:
            header, data = self._runtime_inbound[0]
            word = header if port in (0x58, 0x5A) else data
            if port in (0x58, 0x5A):
                self._runtime_inbound_seen = True
            return (word >> (8 if port in (0x5A, 0x5E) else 0)) & 0xFF
        if not self.active or not self.handles(port):
            return None
        lane = (port - DSP_WINDOW_FIRST) // DSP_WINDOW_STRIDE
        word = self.core.io(0x50 + lane // 2)
        return (word >> (8 * (lane & 1))) & 0xFF

    # 80186 byte port -> (DSP register, which half), from the one table that
    # holds both numberings. The two sides collide on 0x5e and mean different
    # things there: CPU 0x5e is the high byte of the *word*, DSP 0x5e is the
    # *tag*. An older comment here said the resident reads the data from
    # PA14/PA15, which would be registers 0x0e/0x0f; the image reads 0x5f,
    # through the 0x23f0 helper with `#ff5f`. CPU 0x1c is DSP 0x57, which the
    # sender reaches with `#ff57`.
    #
    # The tag and word pairs only. `asic.CPU_TO_DSP` also carries the status
    # and stream registers: the status has its own path below - an
    # acknowledgement sets bits in the DSP's latch rather than replacing it -
    # and the stream is not mirrored on this path at all. Taking the whole
    # table here would start mirroring both.
    MIRROR = asic.mirror("tag", "word")

    def _mirror_port(self, port: int, value: int) -> None:
        if port == 0x1C:
            # The host's writes to 0x1c are acknowledgements, and an ack
            # *frees* the window the DSP is waiting on - so they set bits in
            # PA7 rather than replacing it. The ROM dump proves the direction
            # on hardware: the DSP spins on PA7 bit 1, deposits tag and data,
            # then writes 2 to PA7 (which clears bit 1); the 80186 spins on
            # 0x1c bit 1, reads the pair, and writes 2 to 0x1c. Both wait for
            # the bit *set*, so it is one flag read with opposite sense from
            # each side, not a shared word to copy.
            self._present_to_dsp(value & 0xFF)
            return
        target = self.MIRROR.get(port)
        if target is None:
            return
        cell, half = target
        pair = self._mirror_bytes.setdefault(cell, [0, 0])
        pair[half] = value & 0xFF
        self.core.set_io(cell, pair[0] | (pair[1] << 8))

    def _publish_window(self) -> None:
        if self._call_overlay_active:
            return
        for index in range(0, len(self.window), 2):
            word = self.window[index] | (self.window[index + 1] << 8)
            self.core.set_io(0x50 + index // 2, word)

    def clock_x86(self, count: int = 1) -> None:
        """Advance the board's clock by `count` 80186 instructions.

        The caller no longer has to be a per-instruction hook: everything here
        is frame-paced, so a batch can be handed over at once and the frames
        still land where they did. The counters subtract their period rather
        than resetting to zero, so the average period stays exact even when
        `count` does not divide it.
        """
        self._instructions += count
        if self._instructions - getattr(self, "_probe_clock_last", 0) >= 200_000:  # PROBE
            self._probe_clock_last = self._instructions
            try:
                self.__dict__.setdefault("probe_clock", []).append(
                    (self.core.state()["instructions"], self._instructions, self.core.state()["cycles"]))
            except Exception:
                pass
        # Control is independent of the active/launched DSP guard below.
        # HAL callbacks provide reset silence until actual PCM resumes.
        if getattr(self.line, "codec_direct", False):
            self._sync_physical_control()
        if self.exchange is not None:
            # The loop and the exchange behind it exist from board reset, the
            # same as the codec and before any DSP program is downloaded. A
            # line that only rings once the C50 is up is not a line.
            self._exchange_instructions += count
            while self._exchange_instructions >= self.batch:
                self._exchange_instructions -= self.batch
                self._service_exchange()
        if self.codec is not None:
            # The codec is on the ASIC's own serial bus, not the DSP's, so its
            # bring-up runs from board reset rather than from the download that
            # starts the C50.
            self._codec_instructions += count
            while self._codec_instructions >= LINE_FRAME_INSTRUCTIONS:
                self._codec_instructions -= LINE_FRAME_INSTRUCTIONS
                self._service_codec()
        if not self.active or self.error or (self.boot_rom_enabled and not self.launched):
            return
        if self._runtime_mode and not self._runtime_ready:
            if self._runtime_ready_delay > 0:
                self._runtime_ready_delay -= count
            else:
                self._runtime_ready = True
        self._x86_ticks += count
        if self._x86_ticks < self.batch:
            return
        # The Courier identifies its split as 20 MHz 80186 / 25 MHz C52, and
        # scaling by that alone - `* 5 // 4` - was wrong by nearly six, because
        # it compares a *clock* ratio against an *instruction* count. An 80186
        # instruction is 5.93 cycles; a C50 instruction is one. So per 80186
        # instruction the C50 executes 5.93 x the clock ratio, not the clock
        # ratio.
        #
        # Measured, the harness needed 4.46x more DSP steps than `5 // 4` gave:
        # the supervisor's own dial timeline ran 4.46x slower than the audio it
        # produced, because the C50 was not being given the steps to fill it
        # (docs/hardware-timebase-and-audio-path.md). 5.93 is that correction,
        # from the cycle model rather than from the residual, and it lands
        # within 6% of it - the rest being the DSP's own idling.
        #
        # The remainder is carried rather than truncated, so the average ratio
        # stays exact instead of losing a fraction of a step per batch.
        self._dsp_cycle_debt += self._x86_ticks * self.dsp_cycles_per_x86
        self._x86_ticks = 0
        try:
            if self.sip is not None and self._sip_line is None:
                self.sip.poll()
                if self.daa is not None:
                    self.daa.set_call_progress(self.sip.state)
                if self.sip.state == "connected" and not self._connected_event_queued:
                    # The active receive table maps tag 0x09 to the datapump
                    # ready latch at 0x0682 and tag 0x4d to the successful
                    # call-up handler at physical 0x6f85d. A nonzero low data
                    # byte then records the line state, raises the call flag,
                    # and enters the firmware's online setup.
                    self._publish_connected_event()
                self._sip_rx_samples.extend(
                    self._sip_rx_rate.convert(self.sip.receive_audio())
                )
            # The hybrid is part of the analog front end and is there whether
            # or not a peer socket is, so this is outside the line guard: a
            # standalone AT&T1 has no line and is exactly the case that needs
            # the return.
            self._apply_hybrid_return()
            if self.line is not None:
                self._service_line()
            self._maybe_start_asic_call_engine()
            self._advance_asic_call_phase()
            if (
                self.daa is not None
                and self.daa.off_hook
                and not self.rx_samples
            ):
                if self._call_overlay_active or self.boot_rom_enabled:
                    queued = self._serial_backlog("codec_rx")
                else:
                    queued = self._serial_backlog("rx")
                # The physical DAA continues filling its receive FIFO while
                # the supervisor is still bringing the datapump online. Keep
                # enough board-side audio queued for the five-frame detector
                # debounce; limiting this to one frame deadlocks alternate
                # supervisors whose DSP reports no RX consumption during
                # command parsing.
                queue_limit = (
                    DAA_FRAME_SAMPLES * 5
                    if not self.daa.detector_qualified
                    else DAA_FRAME_SAMPLES
                )
                if queued < queue_limit:
                    count = (
                        DAA_FRAME_SAMPLES if self.line is not None
                        else DAA_FRAME_SAMPLES * 2
                    )
                    samples = []
                    if self._sip_rx_samples:
                        samples = self.daa.render(count)
                        available = min(count, len(self._sip_rx_samples))
                        for index in range(available):
                            samples[index] = self._sip_rx_samples.popleft()
                    elif self._exchange_rx_samples:
                        # The exchange is the line: whatever it puts on the
                        # loop is what the codec hears, tone or far end.
                        available = min(count, len(self._exchange_rx_samples))
                        samples = [
                            self._exchange_rx_samples.popleft()
                            for _ in range(available)
                        ]
                        samples.extend([0] * (count - available))
                    elif self._line_rx_samples:
                        # Use the peer frame as the codec FIFO payload
                        # directly. Mutating a freshly rendered DAA frame
                        # obscured this handoff and left the DSP seeing the
                        # near-zero DAA fallback during V.8.
                        available = min(count, len(self._line_rx_samples))
                        samples = [
                            self._line_rx_samples.popleft()
                            for _ in range(available)
                        ]
                        samples.extend([0] * (count - available))
                    elif self.line is not None or self.exchange is not None:
                        # Do not build a FIFO of synthetic zeroes while the
                        # peer is still producing its first V.8 frame, and
                        # never let the behavioral DAA's tone stand in for a
                        # modeled line that has simply not filled yet.
                        samples = []
                    else:
                        samples = self.daa.render(count)
                    if samples:
                        self._codec_queue_peak = max(
                            self._codec_queue_peak, _peak(samples)
                        )
                    if (
                        (self._call_overlay_active or self._call_resume_pending or self.boot_rom_enabled)
                        and hasattr(self.core, "queue_codec_rx")
                    ):
                        # Hold the far-end waveform in the ASIC codec FIFO
                        # across the call-entry boundary. Sending it through
                        # the idle serial FIFO before the overlay is published
                        # discarded the CI/ANSam burst the caller needs.
                        self._queue_line_audio(samples)
                    else:
                        self.core.queue_serial_rx(samples)
                if (
                    self.exchange is None
                    and self.dial_digits
                    and self.daa.operation == "originate"
                    and self.daa.dial_tone_qualified
                    and (
                        self._asic_call_engine_started
                        or self._call_overlay is None
                    )
                ):
                    self.begin_dialing()
            self._maybe_start_answer_engine()
            self._maybe_start_originate_engine()
            if self._call_resume_pending:
                self._resume_armed_call()
            if self.rx_acquisition_assist:
                self._maybe_assist_t1_acquisition(self.core.serial_state())
            if (not getattr(self, "_native_mailbox_service", False)
                    or not self._run_native_mailbox_service()):
                self._run_dsp_cycles()
                self._collect_dsp_messages()
                if (
                    not self._call_overlay_active
                    and hasattr(self.core, "call_tdm_active")
                    and self.core.call_tdm_active()
                ):
                    # The native scheduler has now crossed the recovered entry
                    # ABI; only this edge publishes the overlay to bridge users.
                    self._call_overlay_active = True
            if self.sip is not None and self._sip_line is None:
                # The loop path already carries this audio, at the line's rate
                # rather than the codec's; taking it again here would send the
                # far end two copies, one of them unresampled.
                samples = self.core.line_tx_samples(self._sip_tx_index)
                self._sip_tx_index += len(samples)
                if samples:
                    self.sip.send_audio(self._sip_tx_rate.convert(samples))
        except RuntimeError as exc:
            self.error = str(exc)

    def sip_clock_waiting(self, count: int) -> bool:
        """Whether this pass ends before every SIP bridge work deadline."""
        return not (
            count <= 0 or getattr(self, '_sip_line', None) is None or self.line is not None
            or self.exchange is None or not self.active or self.error
            or (self.boot_rom_enabled and not self.launched)
            or (self._runtime_mode and not self._runtime_ready)
            or self._x86_ticks + count >= self.batch
            or self._exchange_instructions + count >= self.batch
            or (self.codec is not None
                and self._codec_instructions + count >= LINE_FRAME_INSTRUCTIONS))

    def _clock_sip_waiting(self, count: int) -> bool:
        """Accumulate a quiet SIP pass without delaying any device deadline.

        ROM XF recognition can poll every 64 CPU instructions while the DSP
        and exchange batch is 4096. The full clock does only these counter
        updates between batches. Do not reuse this for a physical codec, an
        inactive/starting core, or a pending runtime-ready transition.
        """
        if not self.sip_clock_waiting(count):
            return False
        self._instructions += count
        if self._instructions - getattr(self, '_probe_clock_last', 0) >= 200_000:
            self._probe_clock_last = self._instructions
            try:
                self.__dict__.setdefault('probe_clock', []).append(
                    (self.core.state()['instructions'], self._instructions, self.core.state()['cycles']))
            except Exception:
                pass
        self._exchange_instructions += count
        if self.codec is not None:
            self._codec_instructions += count
        self._x86_ticks += count
        return True

    def clock_x86_fast(self, count: int) -> bool:
        """`clock_x86` for the service in which nothing moves but the DSP.

        Nearly every service is one: the codec's frame is not due, the line has
        no frame to send, the call state machines have nothing to start and the
        DSP has said nothing. Each of those is a test that comes out the same
        way, and they cost more than the DSP step they surround, so this makes
        them in one place and in the order `clock_x86` does. It returns False,
        having changed nothing, when any of them says there is work; the
        caller then runs `clock_x86` itself.
        """
        if self._clock_sip_waiting(count):
            return True
        core = self.core
        if (
            self._x86_ticks + count < self.batch
            or (self.codec is not None
                and self._codec_instructions + count >= LINE_FRAME_INSTRUCTIONS)
            or not self.fast_clock_static()
        ):
            return False
        # _service_line: the codec has not yet made a batch of samples.
        produced = core.line_tx_writes()
        minimum, max_skip = self.line_service_limits()
        if not (0 < produced - self._line_codec_last < minimum
                and self._line_service_skipped < max_skip):
            return False
        # Committed: the same updates, in the same order.
        self._instructions += count
        if self._instructions - getattr(self, "_probe_clock_last", 0) >= 200_000:  # PROBE
            self._probe_clock_last = self._instructions
            try:
                self.__dict__.setdefault("probe_clock", []).append(
                    (core.state()["instructions"], self._instructions, core.state()["cycles"]))
            except Exception:
                pass
        if self.codec is not None:
            self._codec_instructions += count
        self._x86_ticks += count
        self._dsp_cycle_debt += self._x86_ticks * self.dsp_cycles_per_x86
        self._x86_ticks = 0
        self._line_service_skipped += 1
        try:
            if self._dsp_cycle_debt < 1:
                # _run_dsp_cycles does nothing, so nothing has written.
                writes = self._port_writes(HOST_WORD_CELL)
                tdm_active = core.call_tdm_active()
            else:
                ran, elapsed, writes, tdm_active = core.service_step(
                    max(1, int(self._dsp_cycle_debt)), HOST_WORD_CELL)
                self._dsp_cycle_debt -= elapsed
                if ran > 0:
                    self._dsp_cpi = 0.9 * self._dsp_cpi + 0.1 * max(1.0, elapsed / ran)
        except RuntimeError as exc:
            self.error = str(exc)
            return True
        self.finish_fast_clock(writes, tdm_active)
        return True

    def line_service_limits(self) -> tuple[int, int]:
        """Native polling may step the DSP, but must stop for physical I/O.

        Unlike a socket peer, the physical backend consumes codec samples
        directly. Its 20 ms deadline is the only batching boundary here.
        """
        if getattr(self.line, "codec_direct", False):
            rate = self.codec_sample_rate()
            if (getattr(self, '_exchange_tx_index', 1) > 0
                    and rate != getattr(self, '_physical_codec_rate', rate)):
                # Do not enlarge an in-flight batch when the ADC speeds up.
                return 1, 64
            return max(1, int(rate * getattr(self.line, 'codec_service_seconds', .02))), 64
        return LINE_SERVICE_MIN_SAMPLES, LINE_SERVICE_MAX_SKIP

    def fast_clock_static(self) -> bool:
        """The tests of `clock_x86_fast` that only the harness can change.

        Everything here is bridge, DAA and line state that moves in Python
        alone, which is what lets the worker's native poll take a service
        whenever this held at the last one Python ran.
        """
        daa = self.daa
        core = self.core
        if (
            self.exchange is not None or self.sip is not None
            or (self._audio_only and not getattr(self.line, "codec_direct", False))
            or self.line is None or self.error or not self.active
            or (self.boot_rom_enabled and not self.launched)
            or (self._runtime_mode and not self._runtime_ready)
            or self._call_resume_pending or self.rx_acquisition_assist
        ):
            return False
        if getattr(core, "service_step", None) is None or not hasattr(core, "set_hybrid_return"):
            return False
        # _apply_hybrid_return: nothing to apply.
        off_hook = daa is not None and daa.off_hook
        scale = self.HYBRID_RETURN_OFF_HOOK if off_hook else self.HYBRID_RETURN_ON_HOOK
        if off_hook and self._line_digital:
            scale = 0
        if scale != self._hybrid_return_applied:
            return False
        if getattr(self.line, "codec_direct", False):
            # The audio-only guard makes the synthetic call engines no-ops.
            # Physical hook/ring and ADC/DAC queues move only at the next
            # codec exchange; native polling stops before that exchange.
            return True
        # _maybe_start_asic_call_engine and _advance_asic_call_phase.
        registers = self.asic_registers
        if not (registers.get(0x82) != 0x00A0 or self._call_overlay is None
                or daa is None or not daa.detector_qualified):
            return False
        if (self._asic_call_engine_started and self._call_overlay_active
                and registers.get(0x82) == 0x0060):
            return False
        # The DAA's receive queue: topped up only from samples somebody has
        # queued for it, and the dialer starts only on digits.
        if daa is not None and daa.off_hook and not self.rx_samples and (
                self._sip_rx_samples or self._exchange_rx_samples
                or self._line_rx_samples
                or (self.dial_digits and daa.operation == "originate"
                    and daa.dial_tone_qualified
                    and (self._asic_call_engine_started or self._call_overlay is None))):
            return False
        # _maybe_start_answer_engine and _maybe_start_originate_engine.
        if not (self._v8_armed or self._call_overlay_active or daa is None
                or not daa.detector_qualified):
            if daa.operation == "answer":
                return False
            if daa.operation == "dialing":
                if self.line.peer_off_hook:
                    return False
            elif daa.operation == "originate" and self._commanded_role != "originate":
                return False
        return True

    def finish_fast_clock(self, writes: int, tdm_active: bool) -> None:
        """What `clock_x86_fast` does with the DSP step's result."""
        try:
            # _collect_dsp_messages
            if self.boot_rom_enabled:
                if writes <= self._dsp_mailbox_writes:
                    self._dsp_mailbox_writes = writes
                else:
                    self._collect_dsp_messages()
            if not self._call_overlay_active and tdm_active:
                self._call_overlay_active = True
        except RuntimeError as exc:
            self.error = str(exc)

    def set_timebase(self, timebase: Timebase) -> None:
        """Adopt the board the firmware has just identified itself as.

        Only the DSP ratio is taken from it here. The step debt is left where
        it is: it holds a fraction of one C50 instruction, and the boundary it
        is carried across is an ordinary scheduling batch, not a discontinuity.
        """
        self.timebase = timebase
        self.dsp_cycles_per_x86 = timebase.dsp_cycles_per_x86

    def _service_codec(self) -> None:
        """Advance the silicon DAA by one ASIC service frame.

        The frame is the same 100 ms the line link and the DAA already count,
        so the codec's settling and the line's audio share a time base.
        """
        part = self.codec.codec
        if self.daa is not None:
            part.line_connected = self.daa.line_connected
            part.set_hook(self.daa.off_hook)
        if self.exchange is not None:
            # An attached exchange owns the ring cadence; the standalone ring
            # source is the model for a line with no exchange behind it.
            present = self.exchange.ringing
            part.set_ring(present, present)
        elif getattr(self.line, "codec_direct", False):
            part.set_ring(self.line.peer_ringing, self.line.peer_ringing)
        elif self.ring is not None:
            # A 20 Hz ring fits both half cycles inside a 100 ms frame, so a
            # burst shows on both detectors and silence on neither. Resolving
            # RDTP from RDTN would need a frame shorter than the ring period.
            present = self.ring.present(self._instructions)
            part.set_ring(present, present)
        self.codec.service()
        if self.is3453:
            self.core.set_si3034_line(part.line_connected, part.off_hook,
                                     part.ring_positive or part.ring_negative)

    def _service_exchange(self) -> None:
        """Advance the modeled line by one ASIC frame.

        This is the digital ATA path: the exchange takes the hook state and
        the datapump's transmit block, and answers with what the loop carries
        back. Nothing here reads the dialed number out of the firmware - the
        exchange decodes it from the audio, so the DAA's line state follows a
        call the firmware actually placed.
        """
        # The native Si3034's external hook/ring pins belong to the board,
        # not to the optional Python codec bring-up model. Without this
        # update, API callers without CodecBringUp leave the line-side hook
        # input at its reset value even while the guest seizes the DAA.
        if self.is3453 and self.daa is not None:
            self.core.set_si3034_line(self.daa.line_connected, self.daa.off_hook,
                                     self.exchange.ringing if self.exchange is not None else False)
        # The codec is the clock for both directions, so the line advances
        # when the codec has clocked a frame - not when the 80186 has executed
        # some number of instructions. Those two disagree by about fifteen
        # times here, and pacing the line on the instruction count filled the
        # codec receive queue five times faster than the DSP drained it: the
        # datapump was hearing the line about forty seconds late, which is to
        # say it was hearing whatever was on it before the call came up.
        produced = self.core.line_tx_writes()
        if (getattr(self, '_sip_codec_batch', False)
                and self._sip_line is not None
                and self.boot_rom_enabled
                and produced != self._exchange_codec_last
                and 0 < produced - self._exchange_tx_index < LINE_SERVICE_MIN_SAMPLES):
            # The DSP has already run. Amortize PCM/resampler crossings over
            # at most 16 codec samples (2.23 ms at this ROM's 7200 Hz minimum).
            # _take_line_audio still handles every intervening clock event.
            self._exchange_codec_last = produced
            self._exchange_idle = 0
            return
        if (produced == self._exchange_codec_last
                and produced <= self._exchange_tx_index):
            # No codec clock yet - before the download, or a stalled core. The
            # line still has to run, so fall back to the instruction clock at
            # the same nominal frame.
            self._exchange_idle += self.batch
            if self._exchange_idle < LINE_FRAME_INSTRUCTIONS:
                return
            self._exchange_idle = 0
            self._service_exchange_frame()
            return
        self._exchange_codec_last = produced
        self._exchange_idle = 0
        # Pace on line-rate samples, not codec samples. A 100 ms frame is 720
        # codec samples at 7200 Hz and 960 line samples; counting the codec's
        # against the line's figure ran the line 4/3 slow.
        self._take_line_audio()
        while len(self._exchange_line_buffer) >= LINE_FRAME_SAMPLES:
            self._service_exchange_frame()

    def _service_exchange_frame(self) -> None:
        """One line frame: hand over what the board sent, take what it hears."""
        off_hook = self.daa is not None and self.daa.off_hook
        samples = self._exchange_line_buffer[:LINE_FRAME_SAMPLES]
        del self._exchange_line_buffer[:len(samples)]
        if len(samples) < LINE_FRAME_SAMPLES:
            # The codec clocks whether or not the datapump has a block ready,
            # and what it clocks out is silence. The exchange has to hear that
            # silence: it is the gap that separates two presses of one key.
            samples.extend([0] * (LINE_FRAME_SAMPLES - len(samples)))
        if self._sip_line is not None:
            incoming = self._sip_line.service(off_hook, samples, LINE_FRAME_SAMPLES)
        else:
            incoming = self.exchange.service(off_hook, samples, LINE_FRAME_SAMPLES)
        if incoming:
            self._line_rx_peak = max(self._line_rx_peak, _peak(incoming))
            if (
                (self._call_overlay_active or self._call_resume_pending or self.boot_rom_enabled)
                and hasattr(self.core, "queue_codec_rx")
            ):
                self._queue_line_audio(incoming)
                self._codec_queue_peak = max(
                    self._codec_queue_peak, _peak(incoming)
                )
            else:
                self._exchange_rx_samples.extend(incoming)
        self._carrier_probe.extend(incoming)
        self._observe_carrier_audio()
        if self.exchange.connected and not self._connected_event_queued:
            # The exchange has put the two ends through. On hardware the ASIC
            # is what tells the supervisor that, and the supervisor's dialer
            # parks in command mode until it hears it - this is the board half
            # of the call coming up, not a result the harness invented.
            self._publish_connected_event()
        if self.daa is not None:
            # The DAA reports what the exchange is presenting rather than a
            # state the harness set for it. Dial tone therefore stays on the
            # line until the modem's own digits take it off.
            self.daa.line_state = self.exchange.line_state
            # The five-hit line detector debounces on samples that arrived,
            # and with an exchange attached they arrive from the exchange
            # instead of from the DAA's own generator.
            self.daa.observe(LINE_FRAME_SAMPLES)
            if self.exchange.dialed and self.daa.operation == "originate":
                # Digits on the line are what makes this a dialing seizure.
                self.daa.begin_dialing()
            # What the line heard, which is not the same as what the
            # supervisor asked the board to play. The difference between
            # dial_digits and dial_digits_commanded is the measurement.
            self.dial_digits = self.exchange.dialed

    def _service_audio_line(self) -> None:
        """Exchange PCM at the common line rate, without call-state signalling."""
        self._note_codec_registers()
        self._take_line_audio()
        samples = self._exchange_line_buffer[:LINE_FRAME_SAMPLES]
        del self._exchange_line_buffer[:len(samples)]
        samples.extend([0] * (LINE_FRAME_SAMPLES - len(samples)))
        off_hook = self.daa is not None and self.daa.off_hook
        raw_peak = max(map(abs, samples), default=0)
        if not off_hook:
            samples = [0] * LINE_FRAME_SAMPLES
        self.line.exchange(LineFrame(0, False, False, samples))
        incoming = self.line.receive_audio()
        wire_rx_peak = max(map(abs, incoming), default=0)
        if not off_hook:
            incoming = [0] * len(incoming)
        if incoming:
            self._line_rx_peak = max(self._line_rx_peak,
                                     _peak(incoming))
            self._queue_line_audio(incoming)
        self._audio_line_trace.append({
            "frame": self.line.frames, "instructions": self._instructions,
            "off_hook": off_hook, "codec_tx_read": self._exchange_tx_index,
            "tx_buffered": len(self._exchange_line_buffer),
            "tx_before_hook_peak": raw_peak,
            "tx_wire_peak": max(map(abs, samples), default=0),
            "rx_wire_peak": wire_rx_peak,
            "rx_codec_input_peak": max(map(abs, incoming), default=0),
        })
        if self.daa is not None:
            # A direct wire has no dial tone or ringing. Socket availability
            # indicates the local line connection, never carrier detection.
            self.daa.line_state = "quiet" if self.line.connected else "disconnected"

    # Trans-hybrid return, in 1/256ths. AT&T1 loopback has no line on the
    # other side of the hybrid to lose signal into, so the transmit sample
    # feeds the receive input directly - 256 is unity, with no delay line.
    HYBRID_RETURN_ON_HOOK = 256
    # Off hook the hybrid is terminated by a line and returns only part of the
    # transmit. 26 (-20 dB) is a STAND-IN for the DAA's trans-hybrid loss,
    # which has not been measured. Unity is measured to be wrong: the
    # answerer hears its own 2100 Hz answer tone at full level, its 1800 Hz
    # band (@2f bit 6, tested at 0x9f84 before the CM band) trips, and
    # 0x9fa3 abandons V.8 for the non-V.8 task at 0xb07c before CM arrives.
    HYBRID_RETURN_OFF_HOOK = 26
    # Codec frames.
    HYBRID_RETURN_DELAY = 0

    def _apply_hybrid_return(self) -> None:
        """Track the hook state the hybrid's termination follows."""
        if not hasattr(self.core, "set_hybrid_return"):
            return
        off_hook = self.daa is not None and self.daa.off_hook
        scale = (self.HYBRID_RETURN_OFF_HOOK if off_hook
                 else self.HYBRID_RETURN_ON_HOOK)
        if off_hook and self._line_digital:
            # A digital far end has no two-wire loop to reflect anything.
            scale = 0
        if scale == self._hybrid_return_applied:
            return
        self.core.set_hybrid_return(scale, self.HYBRID_RETURN_DELAY)
        self._hybrid_return_applied = scale

    def _sync_physical_control(self, *, resetting: bool | None = None) -> None:
        """Propagate real board control without a codec clock or PCM batch."""
        if (not getattr(self.line, "codec_direct", False)
                or not self.line.connected or self.error):
            return
        if resetting is None:
            # Once paused, remain paused until actual new-generation PCM is
            # ready. Merely deasserting reset does not prime an audio FIFO.
            resetting = (self.line.resetting or not self.active
                         or (self.boot_rom_enabled and not self.launched))
        off_hook = self.daa is not None and self.daa.off_hook
        try:
            self.line.set_control(off_hook, resetting=bool(resetting))
        except RuntimeError as exc:
            self.error = str(exc)

    def _service_physical_codec(self) -> None:
        """Apple hardware on the native codec grid, without the 8 kHz hop."""
        rate = self.codec_sample_rate()
        if rate <= 0:
            return
        start = self._exchange_tx_index
        produced = self.core.line_tx_writes()
        off_hook = self.daa is not None and self.daa.off_hook
        if produced - start < self.line_service_limits()[0]:
            self._line_instructions += self.batch
            # A stopped codec still needs hook release and hardware pacing.
            if self._line_instructions < LINE_FRAME_INSTRUCTIONS:
                return
        native_receive = hasattr(self.line, 'enable_native_receive')
        if native_receive and getattr(self, '_physical_receive_core', None) is not self.core:
            # The FIFO remains on the hardware clock even when firmware
            # retunes the ADC. No extra receive cushion is inserted.
            self.core.set_line_input_rate(self.line.rate, cushion=0, prepared_only=True)
            self.line.enable_native_receive()
            self._physical_receive_core = self.core
        self._line_instructions = 0
        self._line_codec_last = produced
        self._line_service_skipped = 0
        samples = self.core.line_tx_samples(start)
        self._exchange_tx_index += len(samples)
        events = (self.core.line_tx_clock_events()
                  if hasattr(self.core, "line_tx_clock_events") else [])
        boundaries = []
        for index, event_rate in events:
            if index <= start:
                rate = event_rate
            elif index < self._exchange_tx_index:
                boundaries.append((index - start, event_rate))
        offset = 0
        incoming = []
        for end, next_rate in boundaries + [(len(samples), self.codec_sample_rate())]:
            chunk = samples[offset:end]
            if chunk:
                incoming.extend(self.line.service_codec(chunk, rate, off_hook))
            offset, rate = end, next_rate
        if not samples:
            interval = getattr(self.line, 'codec_service_seconds', .02)
            incoming = self.line.service_codec([0] * max(1, int(rate * interval)), rate, off_hook)
        if incoming:
            self._line_rx_peak = max(self._line_rx_peak, _peak(incoming))
            if native_receive:
                self.core.queue_line_rx(incoming)
            else:
                self.core.queue_codec_rx(incoming)
        self._physical_codec_rate = self.codec_sample_rate()
        if self.daa is not None:
            self.daa.line_state = "quiet" if self.line.connected else "disconnected"
        if (self.line_frame_budget is not None
                and self.line.frames >= self.line_frame_budget
                and self.on_line_frame_budget is not None):
            self.on_line_frame_budget()
            self.on_line_frame_budget = None

    def _service_line(self) -> None:
        """Hand one frame to the far end and take its frame off the line.

        The exchange runs on the instruction clock rather than on hook state,
        because a modem waiting on hook still has to keep the far end's run
        moving.
        """
        if getattr(self.line, "codec_direct", False):
            self._service_physical_codec()
            return
        if self._audio_only:
            # A frame sync is an ADC/DAC conversion whether or not the DSP
            # writes DXR. Use that clock, not CPU instruction counts or TX
            # writes: the former builds a growing audio backlog and the latter
            # deadlocks a silent peer whose transmitter is not running yet.
            # Pace on the AC01/03 serial stream.  This is the same changing
            # codec rate used by _take_line_audio, so one codec-to-line
            # conversion determines both frame cadence and frame contents.
            frames = self.core.line_tx_writes()
            elapsed = max(0, frames - self._audio_codec_frames)
            self._audio_codec_frames = frames
            rate = self.codec_sample_rate()
            if rate:
                self._audio_line_samples_due += elapsed * LINE_RATE / rate
            while self._audio_line_samples_due + 1e-9 >= LINE_FRAME_SAMPLES:
                self._audio_line_samples_due = max(
                    0.0, self._audio_line_samples_due - LINE_FRAME_SAMPLES)
                self._service_audio_line()
            return
        # The codec stream is at the codec's rate, which this firmware runs at
        # 9600 while the line carries 8000. `_queue_line_audio` already
        # converts on the way in; taking the transmit side raw put every tone
        # on the wire at 8000/9600 of its frequency - a 1200 Hz V.22 originate
        # carrier measured 1000 Hz, the 2400 Hz answer carrier 2000, and the
        # 1800 Hz guard tone 1500 - so neither end could train on the other.
        # `_take_line_audio` is the conversion the audio-only path already
        # uses, and it buffers, because six codec samples are five line ones.
        produced = self.core.line_tx_writes()
        # The codec yields a couple of samples per service chunk, and frames
        # are cut on whole-sample counts, so servicing every chunk only adds
        # per-call overhead. Wait for a useful batch, but never longer than
        # LINE_SERVICE_MAX_SKIP chunks, so a stalled clock is still noticed
        # on the same instruction schedule (the skipped chunks are credited
        # to the fallback timer below).
        if (
            0 < produced - self._line_codec_last < LINE_SERVICE_MIN_SAMPLES
            and self._line_service_skipped < LINE_SERVICE_MAX_SKIP
        ):
            self._line_service_skipped += 1
            return
        skipped, self._line_service_skipped = self._line_service_skipped, 0
        self._take_line_audio()
        self._line_service["calls"] += 1
        if produced == self._line_codec_last:
            self._line_service["no_codec_clock"] += 1
            # No codec clock: the C50 is not writing DXR - before the
            # download, or while the datapump is between programs. The peer's
            # frame clock still has to run, so fall back to the instruction
            # clock at the same nominal frame. What it ships is the silence
            # the AC01 would be clocking out anyway.
            off_hook = self.daa is not None and self.daa.off_hook
            self._line_instructions += self.batch * (1 + skipped)
            if self._line_instructions < LINE_FRAME_INSTRUCTIONS:
                return
            if (
                off_hook
                and not self._call_overlay_active
                and self.daa is not None
                and self.daa.operation == "originate"
            ):
                # Before the call overlay is active, pace seizure from the
                # codec stream rather than the much faster calibrated
                # supervisor clock.
                self._line_service["originate_return"] += 1
                return
            self._line_instructions = 0
            self._line_service["fallback_frames"] += 1
            self._service_line_frame()
            return
        self._line_codec_last = produced
        self._line_instructions = 0
        # The AC01 clocks the line continuously and has no buffer to fall
        # behind with, so every whole frame the codec has produced goes out
        # now. Shipping one frame per `LINE_FRAME_INSTRUCTIONS` instead let
        # the backlog grow without bound: the line service only starts once
        # the ROM has launched, by which time the C50 has already written tens
        # of seconds of samples from index zero, and draining them a frame at
        # a time meant each end transmitted audio from the start of the run
        # for ever. Both ends heard nothing but pre-carrier silence.
        while len(self._exchange_line_buffer) >= LINE_FRAME_SAMPLES:
            self._line_service["drained_frames"] += 1
            self._service_line_frame()

    def _called_party_ringing(self) -> bool:
        """Whether the called subscriber's bell is ringing this frame.

        Measured from the last digit the line carried, so it follows the
        number actually dialed rather than anything read out of the firmware.
        """
        if self._last_digit_at is None:
            return False
        return self._called_ring.present(self._instructions - self._last_digit_at)

    def _advance_call_state(self, off_hook: bool, ringing: bool) -> None:
        """Advance the one call state the two subscribers share.

        A switched call has a single state, and it belongs to the exchange
        rather than to either end. Both ends used to decide for themselves
        whether the path was through, from counters only one of them could
        have: the calling end watched the rings it was sending, the answering
        end watched the ring bursts it was receiving, and a leased pair
        matched neither rule on the answering side. The two could therefore
        disagree about whether the call was up, which is a half-connected
        call - one end transmitting into a cut loop.

        Every transition here has exactly one end that is able to make it.
        Only the calling end holds the loop before the call exists, so only it
        can seize and only it can ring; only the called end can answer. Each
        end advertises the furthest point it knows of in its frame and adopts
        `max(mine, the peer's)`, so the state is monotonic and both ends hold
        the same value one frame after it changes.
        """
        state = max(self._call_state, self.line.peer_call_state)
        if state == CALL_CLEARED:
            self._call_state = state
            return
        if off_hook and state < CALL_SEIZED and self._last_digit_at is None:
            # The loop is closed and nothing has been dialed yet: the calling
            # end has the switch's attention. The answering end reaches this
            # too on a leased pair, where there is no switch to seize and the
            # distinction does not matter.
            state = CALL_SEIZED
        if ringing and state < CALL_RINGING:
            # Only the end that collected the digits models the switch that
            # rings the other one.
            state = CALL_RINGING
        if off_hook and self.line.peer_off_hook and state < CALL_ANSWERED:
            if self._last_digit_at is not None:
                # This end dialed. It does not get to decide that its call was
                # answered - it learns that from the frame the called end
                # sends back, the way answer supervision comes back down the
                # line.
                pass
            elif self._commanded_role == "answer":
                # An answering subscriber going off hook against a ringing
                # line is the answer. That is the whole transition.
                if state == CALL_RINGING:
                    state = CALL_ANSWERED
            else:
                # A leased pair: no switch between the two ends, so closing
                # both loops is the connection.
                state = CALL_ANSWERED
        if state >= CALL_ANSWERED and not (off_hook and self.line.peer_off_hook):
            state = CALL_CLEARED
        if state == CALL_ANSWERED and self._call_state != CALL_ANSWERED:
            self._line_service["cut_through_at"] = self.line.frames
            # The originating end has to learn that its call was answered.
            # `set_call_progress` had exactly one caller, on the SIP path, so
            # on the socket the operation stayed "dialing" for the rest of the
            # call. B pulses the DSP reset at its own answer and its datapump
            # runs from there; A's last reset was before it dialed, because it
            # never reached the transition that produces one.
            if self.daa is not None and self.daa.operation == "dialing":
                self.daa.set_call_progress("connected")
        self._call_state = state
        self._line_service["call_state"] = CALL_STATE_NAMES.get(state, state)

    @property
    def _cut_through(self) -> bool:
        """Whether the exchange has the two subscribers on the same path."""
        return self._call_state == CALL_ANSWERED

    def _note_codec_registers(self) -> None:
        if not hasattr(self.core, "codec_state") or getattr(self.core, "closed", False):
            return
        state = self.core.codec_state()
        empty = state.get("rx_empty_frames", 0)
        previous_empty = getattr(self, "_codec_empty_seen", empty)
        if (getattr(self, "_call_state", None) == CALL_ANSWERED and
                self.line is not None and self.line.connected):
            missing = max(0, empty - previous_empty)
            self._line_service["rx_empty_connected"] = self._line_service.get(
                "rx_empty_connected", 0) + missing
            if missing:
                gaps = self._line_service.setdefault("rx_gap_events", [])
                gaps.append({"line_frame": self.line.frames, "samples": missing,
                             "codec_rate": state.get("sample_rate")})
                del gaps[:-32]
        self._codec_empty_seen = empty
        registers = list(state.get("registers", []))
        clock = (state.get("mclk_hz"), state.get("sample_rate"))
        if registers == self._codec_registers_seen and clock == self._codec_clock_seen:
            return
        self._codec_registers_seen = registers
        self._codec_clock_seen = clock
        self._codec_register_history.append({
            "line_frame": self.line.frames if self.line is not None else None,
            "instructions": self._instructions,
            "registers": [f"{value:02x}" for value in registers],
            "output_gain": state.get("output_gain"),
            "input_gain": state.get("input_gain"),
            "sample_rate": state.get("sample_rate"),
            "mclk_hz": state.get("mclk_hz"),
            # Rate changes can leave a frame of pre-converted RX samples in
            # flight. Record it so a clean socket FIFO cannot hide a codec
            # clock mismatch at the retune boundary.
            "codec_rx_pending": state.get("codec_rx_size"),
            "codec_rx_empty_frames": empty,
            "codec_tx_samples": self.core.serial_state().get("line_tx_writes")
                if hasattr(self.core, "serial_state") else None,
        })

    def _service_line_frame(self) -> None:
        """One socket line frame: ship what the codec clocked, take the peer's."""
        self._note_codec_registers()
        off_hook = self.daa is not None and self.daa.off_hook
        samples = self._exchange_line_buffer[:LINE_FRAME_SAMPLES]
        del self._exchange_line_buffer[:len(samples)]
        self._line_tx_index = self._exchange_tx_index
        if len(samples) < LINE_FRAME_SAMPLES:
            # Online mode must keep the peer's frame clock alive even while a
            # callback transition temporarily leaves the datapump without a
            # complete fresh block.
            samples.extend([0] * (LINE_FRAME_SAMPLES - len(samples)))
        # Through-connection. A subscriber dialing is talking to the switch,
        # not to the far end: the digits are collected by the exchange, and
        # the called party is not on the path at all until it answers. Sending
        # the raw transmit frame across from seizure put A's DTMF into B's
        # receiver while B was still on hook being rung, which is not a thing
        # a called subscriber can hear. The exchange cuts through when the
        # call is answered, and stays through for the rest of it.
        ringing = (off_hook and not self.line.peer_off_hook
                   and self._called_party_ringing())
        self._advance_call_state(off_hook, ringing)
        # `samples` stays intact below: the exchange is on this loop and
        # collects the digits from it. Only what crosses to the far
        # subscriber is cut.
        wire = samples if self._cut_through else [0] * len(samples)
        if ringing:
            self._line_service["ring_frames"] += 1
        if self.line.peer_ringing:
            self._line_service["peer_ring_frames"] += 1
            if not self._peer_ring_last:
                self._line_service["peer_ring_bursts"] += 1
                self._peer_ring_runs.append(1)
            elif self._peer_ring_runs:
                self._peer_ring_runs[-1] += 1
        self._peer_ring_last = bool(self.line.peer_ringing)
        self._line_service["peer_ring_runs"] = list(self._peer_ring_runs)[:12]
        self.line.exchange(
            LineFrame(
                instructions=self.line.frames * LINE_FRAME_INSTRUCTIONS,
                off_hook=off_hook,
                # A dialing seizure supplies the network-side ring cadence
                # to the far subscriber. This is call progress, not modem
                # carrier audio; the far DAA still has to qualify it.
                # The far end going off hook trips the ring, as it does on a
                # switch, so the bell stops the moment the call is answered.
                ringing=ringing,
                samples=wire,
                call_state=self._call_state,
            )
        )
        if (
            self.line_frame_budget is not None
            and self.line.frames >= self.line_frame_budget
            and self.on_line_frame_budget is not None
        ):
            self.on_line_frame_budget()
            self.on_line_frame_budget = None
        incoming = self.line.receive_audio()
        if incoming and not self._cut_through:
            # Nothing is connected to this end yet; the loop carries only what
            # the switch puts on it, which the DAA renders locally.
            incoming = [0] * len(incoming)
        if incoming:
            self._line_rx_peak = max(self._line_rx_peak, _peak(incoming))
            if (
                (self._call_overlay_active or self._call_resume_pending or self.boot_rom_enabled)
                and hasattr(self.core, "queue_codec_rx")
            ):
                # Deliver the peer frame at the line exchange boundary. This
                # avoids losing the first CI/ANSam frames between the line
                # socket service and the batched DSP scheduler.
                self._queue_line_audio(incoming)
                self._codec_queue_peak = max(
                    self._codec_queue_peak, _peak(incoming)
                )
            else:
                self._line_rx_samples.extend(incoming)
        self._carrier_probe.extend(incoming)
        self._observe_carrier_audio()
        if self.daa is not None:
            # The socket models the small exchange between the two DAAs. An
            # originating seizure hears dial tone until the firmware starts
            # dialing; after that, loop current follows the far-end hook.
            if self.daa.operation in ("originate", "dialing"):
                # "Until the firmware starts dialing" needs something that
                # notices it has. With an exchange attached that is
                # `exchange.dialed`; on the socket there is no exchange, and
                # the supervisor PC hooks that stand in for one do not fire on
                # this path, so dial tone stayed on the line for the whole
                # call. The firmware dialed regardless - the digits are on the
                # wire - and kept hearing dial tone over the far end's answer
                # tone, so it never left its dial state.
                #
                # A central office drops dial tone when it hears the first
                # digit, and `DtmfDecoder` exists to learn the number that
                # way rather than reading it out of the firmware. Same
                # detector, same rule, applied to the frame going out.
                # Collection continues after the first digit the way the
                # exchange's own "dial-tone" then "collecting" states do, so
                # the number on the wire is the whole number, not its first
                # digit. `begin_dialing` is idempotent once the operation has
                # moved off "originate".
                digits = self._line_dtmf.feed(samples)
                if digits:
                    self.dial_digits += digits
                    # Routing waits this long after the *last* digit for one
                    # more, so every digit pushes the ring back.
                    self._last_digit_at = self._instructions
                    self.begin_dialing()
            if self.daa.operation == "originate":
                self.daa.line_state = "dial-tone"
            else:
                if self.line.peer_ringing:
                    self.daa.line_state = "ringing"
                else:
                    self.daa.line_state = (
                        "quiet"
                        if self.line.peer_off_hook or self.line.connected
                        else "disconnected"
                    )
            # The detector debounce counts samples taken off the loop, and on
            # this path the loop is the socket: the peer frame goes straight
            # into the codec FIFO without passing through `render`, so nothing
            # else advances it. Without this the 0x0649 wait never reaches
            # five, `_maybe_start_asic_call_engine` never releases 0x82, and a
            # leased pair sits off hook exchanging audio forever.
            self.daa.observe(len(incoming))

    def status(self) -> BridgeStatus:
        # Once the core is closed its native reads answer zero (the handle now
        # raises instead), so a status built after `close()` would report a
        # datapump that ran for millions of instructions as never started.
        # Hand back the last one built while it was live.
        if getattr(self.core, "closed", False) and self._last_status is not None:
            return self._last_status
        if self._native_boot is not None:
            self._drain_native_boot()
        if self._native_overlay is not None:
            self._drain_native_overlay()
        status = BridgeStatus(
            active=self.active,
            launched=self.launched,
            boot_rom_enabled=self.boot_rom_enabled,
            bootstrap_bytes=(len(self.bootstrap) or self._last_bootstrap_bytes),
            bootstrap_match=(
                self.bootstrap_match
                if self.bootstrap_match is not None
                else self._last_bootstrap_match
            ),
            bootstraps=self.bootstraps,
            overlay_downloads=self.overlay_downloads,
            overlay_strobes_native=self.overlay_strobes_native,
            boot_strobes_native=self.boot_strobes_native,
            line_service=dict(
                self._line_service,
                buffer_left=len(self._exchange_line_buffer),
                budget_frames=self.line_frame_budget or 0,
                # Read the core's whole transmit array once, at the end, so the
                # count cannot depend on when the bridge happened to sample it.
                resets=list(self._reset_log),
                **self._final_line_tx_scan(),
            ),
            overlay_words_verified=self.overlay_words_verified,
            overlay_words_unreadable=self.overlay_words_unreadable,
            overlay_id=self.overlay_id,
            overlay_match=self.overlay_match,
            overlay_heads=list(self.overlay_heads),
            overlay_destinations=list(self.overlay_destinations),
            overlay_destination_waits=self.overlay_destination_waits,
            transfer_commands=self.transfer_commands,
            mailbox_commands=self.mailbox_commands,
            mailbox_windows=dict(self.mailbox_windows.most_common()),
            runtime_messages=list(self.runtime_messages),
            runtime_message_counts=dict(self.runtime_message_counts.most_common()),
            native_mailbox_services=getattr(self, "_native_mailbox_services", 0),
            configured_scheduling_batch=self._configured_batch,
            scheduling_batch=self.batch,
            scheduling_batch_changes=list(self._scheduling_batch_changes),
            runtime_inbound_delivered=dict(self._runtime_inbound_delivered),
            runtime_message_first_seen=dict(self.runtime_message_first_seen),
            runtime_message_first_pc=dict(self.runtime_message_first_pc),
            runtime_words_queued=self.runtime_words_queued,
            detector_replies=self.detector_replies,
            host_messages_delivered=self.host_messages_delivered,
            dsp_messages_taken=self.dsp_messages_taken,
            dsp_stream_acks=self.dsp_stream_acks,
            rx_acquisition_assist_enabled=self.rx_acquisition_assist,
            rx_acquisition_assisted=self._rx_acquisition_assisted,
            error=self.error,
            dsp=self._core_state(),
            dsp_host_ports=self._dsp_port_census(),
            dsp_mmr_writes=self._dsp_mmr_census(),
            core_codec=self._core_snapshot("codec_state"),
            codec_register_history=list(self._codec_register_history),
            dsp_originated_messages=self.dsp_originated_messages,
            dsp_originated_tags=dict(self.dsp_originated_tags),
            dsp_mailbox_log=self._dsp_mailbox_log(),
            dsp_memory_map=self._core_snapshot("memory_map"),
            asic={
                "registers": {
                    f"{register:02x}": value
                    for register, value in sorted(self.asic_registers.items())
                },
                "writes": {
                    f"{register:02x}": count
                    for register, count in sorted(self.asic_writes.items())
                },
                "call_engine_started": self._asic_call_engine_started,
                "v8_armed": self._v8_armed,
                "commit_edges": self._asic_commit_edges,
                "dsp_register_commits": self._asic_dsp_register_commits,
                "call_overlay_available": self._call_overlay is not None,
                "call_overlay_active": self._call_overlay_active,
                "call_resume_state": self._call_resume_state,
                "connected_event_queued": self._connected_event_queued,
                "carrier_source": self._carrier_source,
                "legacy_carrier_fallback": self.legacy_carrier_fallback,
                "carrier_probe_frames": self._carrier_probe_frames,
                "carrier_best_score": round(self._carrier_best_score),
                "codec_clock_events": (
                    self.core.io_events(
                        limit=32, ports=(0x68, 0x69, 0x6B, 0x6C)
                    )
                    if hasattr(self.core, "io_events") else []
                ),
                "negotiation_audio": self._negotiation_audio_status(),
                "dsp_registers": {
                    f"{register:02x}": ((value & 0xFF) << 8) | (value >> 8)
                    for register, value in sorted(self.asic_registers.items())
                    if 0x13 <= register <= 0x1F
                },
                "rate_writes": [
                    event for event in self.core.data_events()
                    if event["address"] in (0x0304, 0x0306, 0x0308, 0x030A, 0x030C)
                ][-32:] if self._rate_trace_enabled and hasattr(self.core, "data_events") else [],
                "call_cell_writes": {
                    f"{address:04x}": self.core.data_write_count(address)
                    for address in (0x0306, 0x039F, 0xA51B, 0xA517, 0xD2A8, 0xFFF8, 0xFFF9)
                } if hasattr(self.core, "data_write_count") else {},
                "call_cells": {
                    f"{address:04x}": self.core.data(address)
                    for address in (
                        0x006F, 0x0304, 0x0306, 0x035C, 0x039F, 0x03C8, 0x03CA, 0x03FE,
                        0x069C, 0x0B26, 0x0B49, 0xA51B, 0xD2A8,
                        0xFFF8, 0xFFF9, 0xFFFA,
                        0xFFFD, 0xFFFE, 0xFFFF,
                    )
                } if hasattr(self.core, "data") else {},
                "control_82": self.asic_registers.get(0x82, 0),
                "command_protocol": "si3034" if self.is3453 else "asic-call-engine",
                "line_phase": None if self.is3453 else {
                    0x00: "idle",
                    0x20: "enabled",
                    0x60: "start-strobe",
                    0xA0: "engine-held-enabled",
                }.get(self.asic_registers.get(0x82, 0) & 0xE0, "unknown"),
                # Names describe the sequencing recovered from the firmware.
                # C50 reset is controlled by a separate 0xff56/download path;
                # this hold belongs to the ASIC's line/call engine.
                "line_enable": None if self.is3453 else bool(self.asic_registers.get(0x82, 0) & 0x20),
                "start_strobe": None if self.is3453 else bool(self.asic_registers.get(0x82, 0) & 0x40),
                "engine_hold": None if self.is3453 else bool(self.asic_registers.get(0x82, 0) & 0x80),
                "ring_indicate": None if self.is3453 else bool(self.asic_registers.get(0x83, 0) & 1),
            },
            serial_port=self.core.serial_state(),
            # The two ends of the line-audio path, so "the DSP heard nothing"
            # can be told apart from "the exchange sent nothing". The first is
            # the peak the exchange handed back, the second the peak that
            # survived resampling into the codec's queue.
            line_rx_peak=self._line_rx_peak,
            codec_queue_peak=self._codec_queue_peak,
            codec_in_peak=self._codec_in_peak,
            codec_handed_ever=self._codec_handed_ever,
            codec_handed_peak=self._codec_handed_peak,
            codec_handed_at=self._codec_handed_at,
            core_rebuilt_at=self._core_rebuilt_at,
            codec_replayed=self._codec_replayed,
            v8_io_events=(
                self.core.io_events(limit=64, ports=(0x50, 0x52, 0x54, 0x56, 0x58, 0x5A, 0x5C, 0x5E))
                if hasattr(self.core, "io_events") else []
            ),
            dsp_pc_trace=(self.core.pc_trace() if hasattr(self.core, "pc_trace") else [])
            + [{"probe_clock": getattr(self, "probe_clock", [])}],  # PROBE
            dsp_writes=[
                event for event in self.core.data_events()
            ][-int(os.environ.get("COURIER_DSP_TRACE_LIMIT", "4096")):] if self.dsp_write_watch is not None and hasattr(self.core, "data_events") else [],
            dsp_cells={
                name: f"{self.core.data(address):04x}"
                for address, name in self.dsp_peek.items()
            } if self.dsp_peek and hasattr(self.core, "data") else {},
            dsp_data_events=(
                [event for event in self.core.data_events()
                 if (event["address"] in (0x006f, 0x0304, 0x0306, 0x0308, 0x030a, 0x030c, 0x039f, 0x03c8, 0x03ca, 0x035c, 0x069c, 0x0b49)
                     or 0xa000 <= event["address"] <= 0xd2a8)][-128:]
                if hasattr(self.core, "data_events") else []
            ),
            dial_digits=self.dial_digits,
            daa=self.daa.status() if self.daa is not None else None,
            sip=(
                self._sip_line.status() if self._sip_line is not None
                else self.sip.status() if self.sip is not None
                else None
            ),
            line=(
                {**self.line.status(), "rx_peak": self._line_rx_peak,
                 "codec_queue_peak": self._codec_queue_peak,
                 "audio_trace": list(self._audio_line_trace)}
                if self.line is not None else None
            ),
            codec=self.codec.status() if self.codec is not None else None,
            exchange=self.exchange.status() if self.exchange is not None else None,
        )
        self._last_status = status
        return status

    def save_tx_pcm(self, path: str) -> int:
        """Write what the C50 put on the **line**, at the line's rate.

        `line_tx_samples` is at the codec's rate, whatever the firmware has
        programmed - 7,200 Hz on a dial - and writing it raw made the file's
        own name a lie: anything measuring it as line audio read every duration
        short by the ratio. A digit measured at 9,600 against a 7,200 Hz file
        reads 75% of its true length, which is how a 195 ms digit period was
        reported as 146 ms and called a 4.5% match.
        """
        samples = self.core.line_tx_samples()
        rate = self.codec_sample_rate()
        if rate and samples:
            samples = PolyphaseResampler(round(rate), LINE_RATE).convert(list(samples))
        with open(path, "wb") as output:
            for sample in samples:
                output.write(int(sample).to_bytes(2, "little", signed=True))
        return len(samples)

    def _core_state(self) -> dict[str, int | bool]:
        """The C50's registers, from the last sample if the core is gone.

        A run's summary is built after the machine has closed the bridge, and
        a destroyed handle reports every register as zero. Reporting that as
        the processor's final state said a datapump that had just executed
        millions of instructions had never started.
        """
        if getattr(self.core, "closed", False) and self._last_state is not None:
            return self._last_state
        self._last_state = self.core.state()
        return self._last_state

    def _dsp_port_census(self) -> dict[str, dict[str, int]]:
        """Every ASIC port the C52 has touched, not just the mailbox window.

        `io_port_stats` defaults to 0x50-0x5f, so the harness reported the
        mailbox and download window and nothing else - the resident's own
        writes at 0x68, 0x69, 0x6a, 0x6b and 0x6c (its init at 0x8048 and
        again at 0x8158) were outside what anyone could see. The board decodes
        no further than 0x7f (docs/asic-port-map.md), so sweep that and report
        only the ports with traffic.
        """
        if self.core is None or not hasattr(self.core, "io_port_stats"):
            return {}
        if getattr(self.core, "closed", False):
            return self._last_snapshots.get("io_port_stats", {})
        stats = self.core.io_port_stats(range(0x00, 0x80))
        census = {
            port: entry for port, entry in stats.items()
            if entry.get("reads") or entry.get("writes")
        }
        self._last_snapshots["io_port_stats"] = census
        return census

    def _dsp_mmr_census(self) -> dict[str, int]:
        """Writes to the C52's memory-mapped register space, 0x00-0x5f.

        That range is not one thing. `cpuregs_w` answers 0x00-0x35 from the
        part's own registers - IMR, PMST, the ARs, DRR/DXR, the timer and the
        TDM block - which are inside the DSP and never reach the ASIC.
        0x50-0x5f falls through to the I/O space and is the ASIC window. The
        sixteen addresses **between** them, 0x36-0x4f, fall through to
        `m_data[offset]` and are answered from ordinary storage.

        Whether that is right depends on how wide the ASIC's DSP-side decode
        is, which no measurement here settles - 0x50 is a constant in the
        core, not something recovered from the part. So report what the
        firmware actually touches in that gap rather than assuming it is
        empty.
        """
        if self.core is None or not hasattr(self.core, "data_write_count"):
            return {}
        if getattr(self.core, "closed", False):
            return self._last_snapshots.get("dsp_mmr", {})
        census = {}
        for address in range(0x00, 0x60):
            count = self.core.data_write_count(address)
            if count:
                census[f"{address:02x}"] = count
        self._last_snapshots["dsp_mmr"] = census
        return census

    def _core_snapshot(self, name: str) -> Any:
        """The last value `name` reported, kept across the core's destruction.

        Same hazard as `_core_state`: these read through the native handle, and
        once it is gone the C entry points answered zero rather than failing.
        The handle now raises instead, so the last live value is cached here and
        reported after `close()` rather than a zeroed one.
        """
        if not hasattr(self.core, name):
            return {}
        if getattr(self.core, "closed", False):
            return self._last_snapshots.get(name, {})
        value = getattr(self.core, name)()
        self._last_snapshots[name] = value
        return value

    def _dump_register_trace(self) -> None:
        path = os.environ.get("COURIER_DSP_TRACE_FILE")
        if not (path and os.environ.get("COURIER_DSP_TRACE_REGISTER")
                and hasattr(self.core, "register_trace")):
            return
        path = path.replace("{pid}", str(os.getpid()))
        with open(path, "a") as out:
            out.write(json.dumps(self.core.register_trace()) + "\n")

    def close(self) -> None:
        self._dump_register_trace()
        if self._sip_line is not None:
            self._sip_line.close()      # closes self.sip too
        elif self.sip is not None:
            self.sip.close()
        if self.line is not None:
            self.line.close()
        # Sample before the handle goes, so a summary built afterwards still
        # reports where the C50 actually got to. The whole status is taken for
        # the same reason: every core-derived field in it reads through the
        # native handle, and a status built after the destroy used to report a
        # datapump that ran for millions of instructions as never started.
        self._last_state = self.core.state()
        self._dump_dsp_memory()
        try:
            self._last_status = self.status()
        except Exception:
            # A status that cannot be built is not worth failing the close for.
            pass
        self.core.close()
