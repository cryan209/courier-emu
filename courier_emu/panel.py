from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


# The supervisor drives every board output through one read-modify-write latch
# driver, recovered at physical 0x5e2b0 (set), 0x5e2e5 (clear), 0x5e335 (read an
# input port), and 0x5e294 (read the shadow). Callers pass AX = mask << 8 | index,
# where the low byte carries a latch index in bits 0..1 and a validity flag in
# bit 3.
#
# The index-to-port table is at physical 0x5e31c and the matching shadow bytes
# are the five bytes cleared at 0x5e26c:
#
#   index 0 -> port 0x10, shadow 0x064d
#   index 1 -> port 0x12, shadow 0x064e
#   index 2 -> port 0x14, shadow 0x064f
#   index 3 -> port 0x12, shadow 0x0650
#   index 4 -> port 0x14 (read path only)
#
# 0x5e26c seeds the shadows to 0xff, then forces 0x064d = 0xfe and 0x064e = 0xbf.
LATCH_PORTS = (0x10, 0x12, 0x14, 0x12, 0x14)
LATCH_SHADOWS = (0x064D, 0x064E, 0x064F, 0x0650)
PANEL_PORTS = (0x0E, 0x10, 0x12, 0x14)

MAX_PANEL_EVENTS = 512


# Bit names are only claimed where the firmware itself shows what the line does.
# Everything else is reported by its driver-wrapper address so the caller can see
# an unidentified indicator changing rather than a silently discarded write.
# The power-on self test's LED stage walks a nine-entry table at 0x8275f and
# drives each line in turn, one every ~281,500 instructions, then releases them
# in the same order. Nine is the front panel's lamp count, so this is the lamp
# list in the order the board lights them - watching a real self test names
# them. In table order:
#
# Scott read the release sweep off the board and it names eight of the nine:
#
#   idx  port  bit    lamp
#    0   0x12  0x10   (read as HS, but it is the speaker gate - see below)
#    1   0x14  0x40   - no lamp: this is the front-panel button line -
#    2   0x14  0x10   AA          (driven directly)
#    3   0x14  0x01   CD          (driven directly)
#    4   0x10  0x01   OH, and the relay clicks with it
#    5   0x12  0x02   MR
#    6   0x14  0x02   CS          (drops when the port is released)
#    7   0x14  0x80   SYN         (driven directly)
#    8   0x14  0x20   ARQ/FAX
#
# Index 4 reads as a lamp *lighting* mid-sweep rather than going out, because
# OH is not in the group the drive loop lights - which is what the emulated
# run shows too, asserting 0x10 bit 0x01 where every neighbour releases.
#
# Indices 3 and 7 are measured, not inferred from the sweep: driven on the
# board with ATGLK2O0014 against a rest state of 0xff, three blinks on bit 0x01
# and six on bit 0x80. 0x01 blinks CD alone; 0x80 blinks SYN alone.
#
# Port 0x14 reads its *inputs*, not this latch - 0xfe, 0xff and 0x7f all read
# back as 0x7e - so there is no reading the rest state, and 0xff is it: 0x82803
# writes 0xff to release and 0x8282f writes 0xbf to drive bit 0x40 low. An
# earlier attempt used the 0x7e read as its baseline, which held 0x01 and 0x80
# driven throughout, and reported CD and SYN moving together off bit 0x80. That
# was the baseline, not the board.
#
# Releasing the port also drops CS, so CS is driven from here and idles low,
# which corroborates index 6.
#
# What 0x5de57 is doing remains open: it drives 0x01 and 0x80 together for the
# &C setting, and those are now known to be two different lamps.
#
# All nine now account for themselves. Four are measured by driving the bit and
# watching (0x01 CD, 0x10 AA, 0x80 SYN, and 0x02 CS by dropping when released);
# the rest follow from the release order Scott read off the board. The step
# nothing was ever seen at is index 1, 0x14 bit 0x40 - which is the front-panel
# button, so there is no lamp on it to see. That the one silent step lands
# exactly on the one line already known to be an input is the check on the
# whole alignment.
#
# The strap-scan names below describe one use of a line, not the line: the
# board-ID scan at 0x5bfc6 drives the same latches.
OUTPUT_BITS: dict[int, dict[int, str]] = {
    # Port 0x00 is a control latch the ROM builds read-modify-write. 0x81703
    # is a driver over bit 0x40 of it:
    #
    #   pushf ; cli ; in al,0 ; and al,33 ; or al,40 ; out 0,al
    #                          ; and al,33 ; out 0,al ; popf ; ret
    #
    # - bit 0x40 pulsed high then straight back low. The self test calls it
    # once per lamp as it releases them, and 0xa7a1b is a second call site.
    #
    # It was recorded here as the speaker on the strength of that pairing with
    # the ticking heard during the lamp stage. **That is retracted**: driving
    # bit 0x40 directly on the board - 120 toggles over 40 seconds, slow enough
    # to hear individually - produced no sound at all. Either the write does
    # not reach this latch (port 0x14 has exactly that read/write asymmetry) or
    # the ticking comes from something else in that loop. The speaker line is
    # unidentified.
    # The mask keeps 0x01, 0x02, 0x10 and 0x20 and drops 0x04, 0x08 and 0x80,
    # so those three are separately owned: 0x81d8c and 0x81d9a drive 0x04 and
    # 0x08, and 0x8e398 pulses 0x80 the same way inside the C52 transfer code.
    #
    # Nothing here is driven by the harness yet: `on_in` answers port 0 as an
    # XMF-era serial status byte and writes only land in output_latches, so a
    # run cannot currently show the speaker at all. Modelling it is what would
    # let the M and L settings be checked - Scott notes the speaker is not on
    # whenever the line is, so something gates it and that gate is unfound.
    0x00: {
        0x40: "port0-40",
    },
    0x10: {
        # 0x01 and 0x04 are both asserted when the modem goes off hook, 0x01
        # first and 0x04 about 43,500 instructions later (c8fbe then c8fe1 on
        # a 403 dial). The self test separates them: its nine-LED sweep at
        # 82715 drives 0x01 and never touches 0x04 - and Scott reports the
        # relay clicking and the OH lamp lighting during exactly that stage.
        # So 0x01 is the line the relay and the OH lamp follow, and the lamp
        # is not driven independently of it. What 0x04 is remains open; the
        # name below is the older reading and has not been re-derived.
        # The relay and the OH lamp, measured: 0xdf pulls in and lights OH,
        # 0xde releases, with chip-select held low throughout.
        0x01: "hook-relay",
        0x02: "board-02",
        # Not the hook relay, whatever the earlier name said: blinked on the
        # board with everything else held it produces no lamp and no click.
        # It is asserted on a dial, 43,500 instructions after 0x01.
        0x04: "line-04",
        0x08: "nvram-strobe",
        0x10: "nvram-data-in",
        0x20: "nvram-chip-select",
        0x40: "nvram-clock",
        0x80: "board-80",
    },
    0x12: {
        0x01: "indicator-12-01",
        0x02: "id-strap-drive-b",  # driven low at 0x5c001 during the 0x5bfc6 strap scan
        0x04: "indicator-12-04",
        # The fatal blinker at 0x5c77d/0x5c78f toggles this bit in shadow 0x064e,
        # though it emits the shadow on port 0x40 rather than through this latch.
        0x08: "blink-code-bit",
        # Not a lamp: the speaker gate. On the 302, ATM (handler 0xa5f97,
        # entry 'M' of the command table at cs:0x327) stores M0-M3 in [0x5e8];
        # 0x87481 drives this bit low at off-hook for M1/M2 and 0x82612
        # releases it unless M2. ATM0 then ATH1 leaves it high.
        0x10: "speaker-on",
        0x20: "indicator-12-20",
        0x40: "indicator-12-40",
        0x80: "indicator-12-80",
    },
    0x14: {
        # 0x5de57 drives 0x01 and 0x80 together as one pair: with the &C
        # setting at [0x09e9] equal to zero it clears both (0x5de65, 0x5de6b)
        # and with any other value it sets both (0x5de7d, 0x5de83). &C0 is
        # "carrier detect always on", so the cleared level is the asserted one
        # and these two lines are the carrier-detect pair. Which of them is the
        # DTE pin and which is the front-panel CD lamp is not established.
        0x01: "carrier-detect-a",
        0x02: "indicator-14-02",
        0x04: "indicator-14-04",
        # Paired with latch 1 bit 0x02 by 0x5ddc4/0x5dde1, which drive both
        # together while the connection state byte [0x094c] is not 1, 4, or 5.
        0x08: "dte-handshake-b",
        0x10: "id-strap-drive-c",  # driven low at 0x5c015
        0x20: "id-strap-drive-d",  # driven low at 0x5c03d
        0x40: "id-strap-drive-a",  # driven low at 0x5bfed
        0x80: "carrier-detect-b",
    },
}

# Both latch entry points special-case AX == 0x0408 and AX == [0x065c]: the set
# path at 0x5e2b4 jumps into the clear body for them and the clear path at
# 0x5e2e9 jumps into the set body. Signal 0x0408 is board latch 0 bit 0x04, so
# the hook line is asserted by driving its latch bit low. Bit 0x01 is raised for
# exactly the same window (0x5db4e on seizure, 0x5e197 on release), so it is
# reported as the paired off-hook indication rather than a second relay.
#
# The carrier-detect pair follows the same convention: 0x5de65 clears both
# lines for &C0, which is the setting that holds carrier detect asserted.
# The speaker gate is driven low (0x8279b) to switch the speaker on.
ACTIVE_LOW: frozenset[tuple[int, int]] = frozenset(
    {(0x10, 0x04), (0x12, 0x10), (0x14, 0x01), (0x14, 0x80)}
)

# The nine-step self test sweep above is also the front panel's lamp list, so
# it is the one place the board names its own indicators. Restating it as a
# table lets a run report which lamps are lit rather than which latch bits are
# low - index 1 is left out because it is the front-panel button, not a lamp.
#
# HS is not in the table. Index 0 was read as HS from the sweep order, but
# the 302 firmware drives that bit as the speaker gate (ATM; see "speaker-on"
# above), and a real HS lamp does not light on ATH1. Which bit carries HS is
# not established.
#
# Polarity: the sweep releases a port by writing 0xff and drives a lamp by
# pulling its bit low, so the 0x12 and 0x14 lamps are active low - CS
# corroborates this by dropping when the port is released. OH is the exception
# and is measured the other way: 0xdf lights it and pulls the relay in, 0xde
# releases both, so it is active high on port 0x10 bit 0x01.
#
# `evidence` records how each one was pinned down, since four are measured by
# driving the bit and watching the board and the rest follow from the release
# order Scott read off it.
@dataclass(frozen=True)
class Led:
    name: str
    port: int
    mask: int
    active_low: bool
    evidence: str


FRONT_PANEL_LEDS: tuple[Led, ...] = (
    Led("AA", 0x14, 0x10, True, "measured: driven on the board"),
    Led("CD", 0x14, 0x01, True, "measured: three blinks on bit 0x01"),
    Led("OH", 0x10, 0x01, False, "measured: 0xdf lights it and pulls the relay in"),
    Led("MR", 0x12, 0x02, True, "release order, self-test index 5"),
    Led("CS", 0x14, 0x02, True, "measured: drops when the port is released"),
    Led("SYN", 0x14, 0x80, True, "measured: six blinks on bit 0x80"),
    Led("ARQ", 0x14, 0x20, True, "release order, self-test index 8; ARQ/FAX"),
)

# Per lamp, so a transition can be found without scanning the table on every
# panel write.
_LEDS_BY_PORT: dict[int, tuple[Led, ...]] = {
    port: tuple(led for led in FRONT_PANEL_LEDS if led.port == port)
    for port in {led.port for led in FRONT_PANEL_LEDS}
}

MAX_LED_TRANSITIONS = 64


# The hook relay, named out of the table above so `off_hook` can read the bit
# straight from its latch.
#
# Measured on the board: driving port 0x10 bit 0x01 high pulls the relay in and
# lights OH, and releasing it drops both - 0xdf against 0xde, with chip-select
# held low throughout. So it is active *high*, and it is bit 0x01. Bit 0x04,
# blinked the same way with everything else held, does nothing observable at
# all: no lamp, no relay.
#
# Measured on the board: driving port 0x10 bit 0x01 high pulls the relay in and
# lights OH, releasing it drops both - 0xdf against 0xde with chip-select held
# low. Active high, and bit 0x01. Bit 0x04, blinked the same way with
# everything else held, does nothing at all: no lamp, no relay, on or off hook.
#
# This was bit 0x04 active-low until then. Both bits are asserted on a dial -
# 0x01 at c8fbe, 0x04 about 43,500 instructions later at c8fe1 - so the wrong
# reading still produced an off-hook, just late and from the wrong line.
HOOK_RELAY_PORT = 0x10
HOOK_RELAY_BIT = 0x01
# Active low; see "speaker-on" above.
SPEAKER_PORT = 0x12
SPEAKER_BIT = 0x10
# ATL, bit for bit, on the boards whose volume the firmware sets: a 403 as board
# 2 (internal) writes 0x0d, 0x2d, 0x4d and 0x6d off hook for L0 to L3. As board
# 7 (external) it leaves both bits high. The attenuations are assumed; the
# circuit behind the bits has not been measured.
SPEAKER_LEVEL_SHIFT = 5
SPEAKER_GAINS = (0.25, 0.4, 0.63, 1.0)

# OUTPUT_BITS with each port's bits ordered once, at import, rather than on
# every call to `signals` - the panel status is built for each ASIC probe pass.
_SORTED_OUTPUT_BITS: dict[int, tuple[tuple[int, str, bool], ...]] = {
    port: tuple(
        (mask, name, (port, mask) in ACTIVE_LOW)
        for mask, name in sorted(bits.items())
    )
    for port, bits in OUTPUT_BITS.items()
}

INPUT_BITS: dict[int, dict[int, str]] = {
    0x10: {
        0x08: "nvram-ready",  # polled at 0x5cde1 before every NVRAM transfer
        0x10: "nvram-data-out",
        0x80: "board-option-80",  # sampled at 0x5c029 into flag byte 0x017a
    },
    0x12: {
        # Sampled at 0x5e375, re-polled at 0x5e395, and re-polled again at
        # 0x5e3b5. A low reading sets [0x0659] bit 0x80 and clears [0x0652]
        # bit 0x04; the two transitions post supervisor events 6 and 7, and
        # 0x5e887 turns a low reading into event 10 when S14 bit 0 is set.
        # That is the DTE's DTR line, and the S14 gate is what the
        # `dtr-override` option switch clears.
        0x40: "dte-dtr",
    },
    0x14: {
        0x02: "ring-detect",  # sampled at 0x70fb4 and 0x70fc1 by the answer machine
        0x08: "id-strap-sense",  # common return of the 0x5bfc6 strap scan
    },
}

# The answer machine at 0x70fb4 reads the ring detector with a direct
# `in al, 0x14` rather than through the latch driver, and every state waits on
# an edge of this bit.
RING_DETECT_PORT = 0x14
RING_DETECT_BIT = 0x02


# The board identifies itself at 0x5bfc6 by driving four latch lines low one at
# a time and sampling a common sense line, shifting each sample into a four-bit
# code with `rcl bx,1`. The order below is the order the scan shifts them in.
STRAP_DRIVE_LINES: tuple[tuple[int, int, int], ...] = (
    (0x14, 0x40, 3),  # cleared at 0x5bfed
    (0x12, 0x02, 2),  # cleared at 0x5c001
    (0x14, 0x10, 1),  # cleared at 0x5c015
    (0x14, 0x20, 0),  # cleared at 0x5c03d
)
STRAP_SENSE_PORT = 0x14
STRAP_SENSE_BIT = 0x08

# 0x5c051 indexes the table at 0x5c06b with that code and 0x5c05c stores the
# result as the board capability byte at 0x0a02. A zero entry means "no board":
# 0x5c064 stores zero and the scan reports failure.
BOARD_CAPABILITY: tuple[int, ...] = (
    0x00, 0x00, 0x29, 0x00, 0x00, 0x14, 0x00, 0x22,
    0x00, 0x28, 0x00, 0x42, 0x28, 0x22, 0x48, 0x00,
)

# Capability bit 0x40 sends 0x5bb0f straight to the fatal blinker, so codes 11
# and 14 describe a board this firmware refuses to run on.
USABLE_BOARD_IDS: tuple[int, ...] = tuple(
    code
    for code, capability in enumerate(BOARD_CAPABILITY)
    if capability and not capability & 0x40
)

# Bit 0x08 is the "settings EEPROM fitted" bit every NVRAM path tests, which
# narrows a Courier with NVRAM to codes 2, 9, and 12. Which of those a given
# board revision actually straps is not established from the image alone, so
# the lowest is the default and `--board-id` selects another.
NVRAM_BOARD_IDS: tuple[int, ...] = tuple(
    code for code in USABLE_BOARD_IDS if BOARD_CAPABILITY[code] & 0x08
)
DEFAULT_BOARD_ID = NVRAM_BOARD_IDS[0]


# The option switches are input bits on the same latch ports, sampled with
# `mov ax, mask << 8 | index; call 0x2d4a`. The firmware reads a *closed*
# switch as a low bit, so the sense is inverted, and each one also records
# itself in the switch shadow word at [0x0659].
#
# Six are read while the profile is built at 0x63d31..0x63ec2; the carrier
# detect switch is read separately at 0x5e3cf. Every entry below was confirmed
# by running `ATI4` with that one input bit pulled low and diffing the profile
# the firmware prints, so the names describe an observed setting change rather
# than an inferred one. Mapping them onto the switch numbers printed on the
# case still needs a physical unit.
DIP_SWITCHES: dict[str, tuple[int, int, str]] = {
    # name: (port, mask, what the firmware does when the switch reads closed)
    "result-codes": (0x14, 0x20, "0x63e2e clears the quiet setting at [0x092f]: Q0"),
    "quiet-answer": (0x12, 0x08, "0x63e54 sets [0x092f] to 2: Q2"),
    # 0x63e40 gates this one on board capability bits 0x08 and 0x20, so it does
    # nothing on the board codes this harness can run as.
    "quiet-answer-alt": (0x12, 0x80, "0x63e75 sets [0x092f] to 2: Q2"),
    "numeric-results": (0x10, 0x02, "0x63e17 leaves [0x092e] clear: V0"),
    "no-echo": (0x12, 0x10, "0x63e93 leaves [0x092d] clear: E0"),
    # 0x63d31 leaves S14 at zero instead of loading the flash default. Bit 0 of
    # S14 is what 0x5e89f tests before it turns a low DTR reading into event 10,
    # so a closed switch is the DTR override position.
    "dtr-override": (0x12, 0x20, "0x63d48 leaves S14 at [0x094e] clear"),
    # 0x5e3cf drives the &C setting rather than a profile default, and it is the
    # only switch read outside the profile builder.
    "carrier-detect-override": (0x14, 0x04, "0x5e3e1 clears [0x09e9]: &C0, CD forced on"),
    # 0x63ead leaves [0x08de] — S0, rings before answering — at the zero stored
    # by 0x63e0b instead of copying the flash default of 1 into it.
    #
    # This is switch 5 on the case, the first of these mapped against the
    # physical unit: Scott reports the board makes the end with switch 5 on
    # the answerer of a leased pair. Auto answer is what picks the answering
    # end, so switch 5 on is the position that leaves S0 at its flash
    # default — i.e. this input *open*, since the firmware reads a closed
    # switch low and a closed one here suppresses the answer. Read "closed"
    # below as switch 5 off.
    "no-auto-answer": (0x14, 0x10, "0x63eb5 leaves S0 at [0x08de] clear"),
}

# The 20 MHz 302/403 resident profile builder samples a different switch
# wiring from the XMF supervisor. Its input selector 3 is port 12h; selector
# 4 is port 14h. See IDSDL302 87daa..87e69 and 82876.
ROM_DIP_SWITCHES = {
    "result-codes": (0x12, 0x01),
    "numeric-results": (0x12, 0x02),
    "no-auto-answer": (0x12, 0x04),
    "no-echo": (0x12, 0x08),
    "quiet-answer": (0x12, 0x10),
    "quiet-answer-alt": (0x12, 0x80),
    "dtr-override": (0x12, 0x20),
    # NOT carrier-detect-override, which is what this used to be mapped to.
    # Port 0x14 bit 0x40 is the front-panel momentary button: 0x877cd runs the
    # power-on self test when it reads low, and 0x87e34 then spins *while* it
    # reads low, waiting for release - which is a push-button, not a switch a
    # profile could be built from. Mapping a DIP name onto it made
    # `--dip carrier-detect-override` boot the ROM images into the self test,
    # and Scott confirms the board only runs it with the button held down.
    #
    # Where carrier-detect-override actually lives on these builds is not
    # established. Port 0x14 bit 0x20 (read at 0x88360) is the candidate - it
    # is the only other 0x14 line in the switch group - but nothing has been
    # shown to connect it to [0x09e9]/&C yet, so it is left unnamed rather
    # than guessed at a second time.
}

# Port 0x14 bit 0x40, held low. Not a DIP switch: see above.
FRONT_PANEL_BUTTON = (0x14, 0x40)

# A directly attached DTE wants the modem to report result codes, which is the
# closed position of that switch. Everything else idles open, matching an input
# that is not driven — which for `no-auto-answer` means S0 keeps its flash
# default of 1 and the modem answers on the first ring.
DEFAULT_DIP_CLOSED: frozenset[str] = frozenset({"result-codes"})

# A modem on a dedicated line has no DTE holding DTR up and no dial tone or
# ring supervision to lean on, so it has to ignore DTR and hold carrier detect
# asserted. Auto answer is left on by leaving `no-auto-answer` open.
# The two ends of a leased pair are not strapped alike: switch 5 picks which
# one answers, so the originating end is the dedicated-line strap with auto
# answer suppressed. Nothing distinguishes the ends otherwise.
DIP_PRESETS: dict[str, frozenset[str]] = {
    "default": DEFAULT_DIP_CLOSED,
    "dedicated-line": frozenset(
        {"result-codes", "dtr-override", "carrier-detect-override"}
    ),
    "dedicated-line-originate": frozenset(
        {"result-codes", "dtr-override", "carrier-detect-override",
         "no-auto-answer"}
    ),
}


def _names(port: int, value: int, table: dict[int, dict[int, str]]) -> list[str]:
    bits = table.get(port, {})
    return [name for mask, name in sorted(bits.items()) if value & mask]


def _asserted(port: int, mask: int, value: int) -> bool:
    level = bool(value & mask)
    return not level if (port, mask) in ACTIVE_LOW else level


@dataclass
class PanelEvent:
    instruction: int
    port: int
    value: int
    changed: int
    pc: int
    initial: bool = False

    def describe(self) -> str:
        if self.initial:
            return (
                f"i={self.instruction} port={self.port:#04x} value={self.value:#04x} "
                f"pc={self.pc:#07x} initial"
            )
        # Report the assertion of each signal, not the raw latch level, so the
        # inverted hook line reads the same way as every other line.
        bits = OUTPUT_BITS.get(self.port, {})
        parts = [
            ("+" if _asserted(self.port, mask, self.value) else "-") + name
            for mask, name in sorted(bits.items())
            if self.changed & mask
        ]
        return (
            f"i={self.instruction} port={self.port:#04x} value={self.value:#04x} "
            f"pc={self.pc:#07x} {' '.join(parts)}".rstrip()
        )


@dataclass
class CourierPanel:
    """Observable state of the board control latches and front-panel drivers."""

    latches: dict[int, int] = field(default_factory=dict)
    writes: dict[int, int] = field(default_factory=dict)
    events: list[PanelEvent] = field(default_factory=list)
    truncated: bool = False
    board_id: int | None = None
    dip_closed: frozenset[str] = DEFAULT_DIP_CLOSED
    led_transitions: dict[str, list[tuple[int, bool]]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.board_id is not None and not 0 <= self.board_id <= 15:
            raise ValueError(f"board id {self.board_id} is outside the four-bit strap range")
        unknown = set(self.dip_closed) - set(DIP_SWITCHES)
        if unknown:
            known = ", ".join(sorted(DIP_SWITCHES))
            raise ValueError(f"unknown option switch {sorted(unknown)}; known switches are {known}")

    def dip_input(self, port: int, *, rom: bool = False) -> int:
        """Return the mask of bits this port's closed option switches pull low.

        A switch whose wiring on the ROM builds is not established is left out
        rather than driven at a guessed bit - `unwired_switches` reports it, so
        a run that asked for one can see it did nothing. Guessing here is what
        put `carrier-detect-override` on the front-panel button and booted
        every dedicated-line run into the self test.
        """
        low = 0
        for name in self.dip_closed:
            if rom:
                wiring = ROM_DIP_SWITCHES.get(name)
                if wiring is None:
                    continue
                switch_port, mask = wiring
            else:
                switch_port, mask = DIP_SWITCHES[name][:2]
            if switch_port == port:
                low |= mask
        return low

    def unwired_switches(self, *, rom: bool = False) -> list[str]:
        """Closed switches this build has no established wiring for."""
        if not rom:
            return []
        return sorted(set(self.dip_closed) - set(ROM_DIP_SWITCHES))

    def dip_state(self) -> dict[str, str]:
        return {
            name: "closed" if name in self.dip_closed else "open"
            for name in sorted(DIP_SWITCHES)
        }

    @property
    def board_capability(self) -> int | None:
        """The byte 0x5c05c would store at 0x0a02 for the configured straps."""
        if self.board_id is None:
            return None
        return BOARD_CAPABILITY[self.board_id]

    def strap_sense(self) -> bool:
        """Return the level the identification sense line presents right now.

        The scan holds every drive line high and pulls exactly one low, so the
        line reports that strap's bit. With no line pulled low it idles high,
        which is also what 0x5bfe8 requires before the scan will proceed.
        """
        if self.board_id is None:
            return True
        for port, mask, index in STRAP_DRIVE_LINES:
            if not self.latches.get(port, 0xFF) & mask:
                return bool((self.board_id >> index) & 1)
        return True

    def observe_write(self, port: int, value: int, pc: int, instruction: int) -> None:
        if port not in PANEL_PORTS:
            return
        value &= 0xFF
        previous = self.latches.get(port)
        self.latches[port] = value
        self.writes[port] = self.writes.get(port, 0) + 1
        changed = 0xFF if previous is None else previous ^ value
        if not changed:
            return
        for led in _LEDS_BY_PORT.get(port, ()):
            if not changed & led.mask:
                continue
            history = self.led_transitions.setdefault(led.name, [])
            if len(history) < MAX_LED_TRANSITIONS:
                history.append((instruction, self.led_lit(led) is True))
        if len(self.events) < MAX_PANEL_EVENTS:
            self.events.append(
                PanelEvent(instruction, port, value, changed, pc, initial=previous is None)
            )
        else:
            self.truncated = True

    def led_lit(self, led: Led) -> bool | None:
        """Whether one lamp is lit, or None if its latch was never written."""
        value = self.latches.get(led.port)
        if value is None:
            return None
        level = bool(value & led.mask)
        return not level if led.active_low else level

    def leds(self) -> dict[str, str]:
        """Current state of every named front-panel lamp."""
        return {
            led.name: {None: "unknown", True: "on", False: "off"}[self.led_lit(led)]
            for led in FRONT_PANEL_LEDS
        }

    def led_diagnostic(self) -> dict[str, Any]:
        """Per lamp: its state now, its latch bit, and how it has moved.

        The transition list is what makes this a diagnostic rather than a
        snapshot - a lamp that blinked during the self test and went out again
        reads as "off" now, and the count is the only thing that shows it ever
        worked.
        """
        report: dict[str, Any] = {}
        for led in FRONT_PANEL_LEDS:
            transitions = self.led_transitions.get(led.name, [])
            report[led.name] = {
                "state": {None: "unknown", True: "on", False: "off"}[self.led_lit(led)],
                "latch": f"{led.port:#04x}",
                "bit": f"{led.mask:#04x}",
                "active_low": led.active_low,
                "evidence": led.evidence,
                "transitions": len(transitions),
                "first_lit": next(
                    (instruction for instruction, lit in transitions if lit), None
                ),
                "last_change": transitions[-1][0] if transitions else None,
            }
        return report

    def format_leds(self) -> str:
        """One line of lamps: a lit one in capitals, an unlit one dimmed to dots."""
        parts = []
        for led in FRONT_PANEL_LEDS:
            lit = self.led_lit(led)
            if lit is None:
                parts.append("?" * len(led.name))
            elif lit:
                parts.append(led.name)
            else:
                parts.append("." * len(led.name))
        return " ".join(parts)

    def signals(self) -> dict[str, bool]:
        """Return the asserted state of every named output line."""
        state: dict[str, bool] = {}
        for port, bits in _SORTED_OUTPUT_BITS.items():
            value = self.latches.get(port)
            if value is None:
                continue
            for mask, name, active_low in bits:
                level = bool(value & mask)
                state[name] = not level if active_low else level
        return state

    @property
    def off_hook(self) -> bool:
        """Whether the hook relay is pulled in.

        This is read on every panel-port OUT, so it reads the one latch bit
        that carries it rather than naming every output line to look one up.
        """
        value = self.latches.get(HOOK_RELAY_PORT)
        if value is None:
            return False
        return bool(value & HOOK_RELAY_BIT)

    @property
    def speaker_on(self) -> bool:
        """Whether the firmware has opened the speaker's gate (ATM, off hook)."""
        return not self.latches.get(SPEAKER_PORT, 0xFF) & SPEAKER_BIT

    @property
    def speaker_gain(self) -> float:
        if not self.speaker_on:
            return 0.0
        return SPEAKER_GAINS[self.latches[SPEAKER_PORT] >> SPEAKER_LEVEL_SHIFT & 3]

    def status(self) -> dict[str, Any]:
        return {
            "latches": {f"{port:#04x}": value for port, value in sorted(self.latches.items())},
            "writes": {f"{port:#04x}": count for port, count in sorted(self.writes.items())},
            "signals": self.signals(),
            "leds": self.leds(),
            "led_panel": self.format_leds(),
            "led_diagnostic": self.led_diagnostic(),
            "off_hook": self.off_hook,
            "board_id": self.board_id,
            "board_capability": self.board_capability,
            "dip_switches": self.dip_state(),
            "events": [event.describe() for event in self.events],
            "events_truncated": self.truncated,
        }
