# Firmware catalogue

This directory is the entry point for firmware assets.  It intentionally does
not duplicate every image: established source-family locations under `docs/`
remain where they were found and are listed below.  The only relocated asset
set is the previously generic `docs/New Folder With Items/`, now
`firmware/legacy-usrobotics/`.

For compatibility before experimenting or flashing, read the evidence-backed
[firmware lineage map](../docs/firmware-lineage.md). It separates 20.16 MHz
and 25 MHz analog images from the incompatible 386EX I-modem/ISDN family and
marks regional classifications that remain unproven.

## Primary Courier images (kept in `docs/`)

These are the six 736 KiB XMF supervisor/DSP containers used by the emulator.
Each directory retains its companion `Firmware.txt` and its original ZIP.

| Version | Extracted image | Original archive |
| --- | --- | --- |
| 2.1.1 | `docs/3453Bv2.1.1/3453Bv2.1.1.xmf` | `docs/3453Bv2.1.1.zip` |
| 2.2.05 | `docs/3453Bv2.2.05/main2205.XMF` | `docs/3453Bv2.2.05.zip` |
| 2.3.12 | `docs/3453C_v2.3.12/MAIN_2.3.12.XMF` | `docs/3453C_v2.3.12.zip` |
| 2.3.15 | `docs/3453C_v2.3.15/MAIN_2.3.15.XMF` | `docs/3453C_v2.3.15.zip` |
| 2.3.31 | `docs/3453C_v2.3.31/MAIN_2.3.31.XMF` | `docs/3453C_v2.3.31.zip` |
| 2.3.33 | `docs/3453C_v2.3.33/2_3_33.XMF` | `docs/3453C_v2.3.33.zip` |

The XMF payloads are ignored by Git because they are redistributable binary
inputs; the small provenance files and archives remain tracked.

## Active local inputs (kept at repository root)

The emulator's convenient working-copy inputs deliberately remain at the root:
`3453Bv2.1.1.xmf`/`main211.xmf`, `main2205.XMF`, `MAIN_2.3.12.XMF`,
`MAIN_2.3.15.XMF`, `MAIN_2.3.31.XMF`, and `2_3_33.XMF`; plus
`IDSDL302.ROM`, `IDSDL302.XMD`, `SDL0430.XMD`, `SV_49.XMD`, `SV25.XMD`,
`Ie030002.nac`, and `Ie030002.xmp`.  They are ignored local binary inputs.
Several duplicate the catalogued source copies, but they are intentionally kept
where command-line experiments and ad-hoc analysis expect them.

## Legacy USRobotics collection (relocated here)

`legacy-usrobotics/` is an imported collection of firmware updaters, their
expanded payloads, and supporting installers.  Package archives stay next to
their extracted directories so provenance is preserved.

| Family | Firmware payloads | Notes |
| --- | --- | --- |
| ID_SDL 3.02 | `IDSDL302.XMD`, `IDSDL302.ROM`, `idsdl302/IDSDL302.ROM` | The two ROM files are byte-identical; SHA-256 `49f4182c…f2ccc5`. |
| ID_SDL 4.01–4.03 | `ID20C401`, `ID20C403`, `ID20D401`–`ID20D403`, `ID25C403`, `ID25D401`–`ID25D403` `.XMD` files | Each has an adjacent extracted updater directory and/or ZIP. |
| Sportster/V.90 SDL | `SDL0430N/SDL0430N.XMD`, `SDL0430X/SDL0430.XMD`, `SDL0430X 2/SDL0430.XMD`, `SDL_V90 2/SV_49.XMD`, `SV_49.XMD`, `SDL1202I/V90XX.XMD` | The two SDL0430X payloads and the two SV_49 payloads are duplicate pairs. |
| Other modem images | `2332-sdl302/Ie030002.nac`, `2332-x302*/Ie030002.xmp`, `1.00.015.dlf`, `v1_00_20120820.hex`, `v1_17_20140619.hex` | Keep the matching ZIP/RAR/EXE updater packages with these files. |

There are 16 `.XMD` payload files in this collection.  See
[`docs/xmd-container.md`](../docs/xmd-container.md) for its container format,
and use the paths above rather than the old generic import directory.

## Other established firmware archives (kept in `docs/`)

- `docs/usrdl/` — USRobotics download/update packages (12 MB).
- `docs/x2/` — x2, V.90, HiPer DSP/NMC, and NETServer-era packages (209 MB).
  This is a mixed I-modem and Total Control/NETServer collection; see
  [`docs/x2/README.md`](../docs/x2/README.md) before treating packages as
  interchangeable.
- `docs/pm/` — PM modem firmware revisions (`pm3_3.5`, `pm3_3.8`,
  `pm3_3.9`, and `pm3_3.9b9`).
- `docs/494-01.zip`, `docs/5436-files.zip`, `docs/MODEM.RAR`, and
  `docs/R54548.EXE` — standalone archived firmware/update material whose
  original names are retained until their hardware provenance is identified.

### Running early V.34 and x2 Couriers

| Package under `docs/usrdl/` | Supervisor / DSP | Verified V.34 rate |
| --- | --- | --- |
| `sdl_intl.exe`, January 1995 CCITT | 6.0 / 11.3 | 28,800 |
| `sdl_44.exe`, July 1995 UK | 6.2.2 / 1.2.2 | 33,600 |
| `sdl_61.exe` and `sdlpallb.zip`, November 1995 Australian and international | 6.2.2 / 1.2.2 | 33,600 |
| `sdl0716.exe`, May 1996 Courier V.Everything PCMCIA | 7.1.6 / 1.4.2 | 33,600 |
| `crintl72.zip`, October 1997 Courier x2 | 7.2.4 / 2.2.7 | 33,600 |

The Australian and international packages carry the same firmware stream.
The extractor removes DOS array padding, verifies each record, places it in
flash by segment address, and writes the two Courier boot CRCs. It uses only
the first stream. The 1997 XMD package supplies a whole flash image instead.
All five images use the 20.16 MHz supervisor and the same C5x mask ROM. The
UK package's release notes recommend `S54=64` to disable V.8 CI, so the
V.34+ desktop regressions use that setting.

From the repository root, with Python 3.10 or newer:

```sh
roms=$(mktemp -d)
dsp="$PWD/dumps/dsp-onchip-rom-20mhz-8k/c5x-onchip-rom-8k.bin"
python3 -m courier_emu.courier_sdl docs/usrdl/sdl_intl.exe "$roms/ccitt.rom"
python3 -m courier_emu.courier_sdl docs/usrdl/sdl_44.exe "$roms/uk.rom"
python3 -m courier_emu.courier_sdl docs/usrdl/sdl_61.exe "$roms/au.rom"
python3 -m courier_emu.courier_sdl docs/usrdl/sdl0716.exe "$roms/pcmcia.rom"
python3 -m courier_emu.courier_sdl docs/usrdl/crintl72.zip "$roms/courier724.rom"
cmake -S courieremulib -B "$roms/build" -DCMAKE_BUILD_TYPE=Release \
  -DCOURIER_DSP_ROM="$dsp" -DCOURIER_UK_V34_ROM="$roms/uk.rom" \
  -DCOURIER_CCITT_V34_ROM="$roms/ccitt.rom" -DCOURIER_AU_V34_ROM="$roms/au.rom" \
  -DCOURIER_PCMCIA_ROM="$roms/pcmcia.rom" -DCOURIER_X2_724_ROM="$roms/courier724.rom" \
  -DCOURIER_PCMCIA_PEER_ROM="$PWD/dumps/courier-board-21210-capture-403/courier-board.rom"
cmake --build "$roms/build" --target courier_pair courier_fax
ctest --test-dir "$roms/build" -R '^legacy-' --output-on-failure
```

The data regressions require the negotiated mode and verify 2,000 bytes in
each direction. The three 1995 desktop images also pass at 28,800 bps V.FC.
The PCMCIA card passes at 16,800 bps HST with `B1` and 10 dB line loss, both
with another card and with a desktop 4.03 Courier. The optional peer ROM
adds the mixed calls in both directions for V.34 and HST.

The PCMCIA Class 1 tests send a 3,091-byte page at 4,800, 9,600 and 14,400
bps. The harness talks to SDL0716 at 115200 baud and sends zero fill after
the six end-of-page markers so the card's truncated transmit tail does not
remove them. The tests still check all six markers, not just the page data.

The card's firmware needs a board strap with bit 3 set, an active-low hook
relay output, and a direct integer codec divider in port 68h.
The original SDL0716 firmware reports `ATI0` = `3367` and `ATI7` = `US/Canada
PCMCIA`, with HST, V.32bis, V.32terbo, V.FC, V.34+, and Class 1 / Class 2.0
fax. `3367` is the firmware's identifier, not a confirmed retail part number.

The updater contains the original 209-byte Card Information Structure (CIS)
at offset `0x7d849` in the extracted ROM. It identifies `USRobotics` /
`PCMCIA V.Everything` / `V7.1`. The unmodified tuples produce the hardware ID
`PCMCIA\USRobotics-PCMCIA_V.Everything-3D75`, matching `MDMUSRCR.INF` in
`docs/usrdl/22597sdl.exe`, not the older 28.8 card's `...28800_DATA/FAX-92A2`.

The `courier_pcmcia` device in 86Box reads those bytes from the supplied ROM;
its configuration registers start at `0x1e6` and its fixed I/O configurations
are COM1, COM3, COM2, and COM4, in that order. This is original firmware and
CIS, not a physical card dump. `tools/86box_roms.py` installs the supervisor
image as `modem/courier/courier716_pcmcia.bin` alongside
the shared `tms320c5x.bin`. The guest smoke test programs a Cirrus PD6722 to
power the cards, read attribute memory, configure each card's COR, and map
its UART before dialing:

```sh
python3 tools/86box_call_smoke/run.py --box "$box" --roms "$box_roms" \
  --at "$cmos_325ax" --port-speed 115200 --firmware pcmcia \
  --setup '&F1V1Q0' --called-setup '&F1V1Q0S0=1' --connect 33600/ARQ/V34
```

`$cmos_325ax` is the 325AX CMOS file described in the harness's `--at` help.
The guest test passed at 33,600 bps V.34/LAPM/V.42bis with 2,000 exact bytes
in each direction: card to card, `--called-firmware v403` for card to
desktop, and `--firmware v403 --called-firmware pcmcia` for desktop to card.
All three pairings also passed at 16,800 bps HST: append `B1` to the caller
setup, insert `B1` before `S0=1` on the answerer, and use
`--connect 16800/ARQ/HST`.
The boot-floppy test configures the controller directly, without a guest OS.
Separately, [Windows 95 matched the original INF and used the card as COM3](../artifacts/86box-courier-pcmcia-win95/README.md).
Its built-in modem probe failed, but a Win32 serial program got `OK` and
read the card's `ATI3` banner at 115200 baud. A second Win32 program made
real calls between the card on COM3 and a desktop Courier on COM1, with
2,000 exact bytes each way. Windows Dial-Up Networking also called the
local 86Box PPP peer at 33,600 bps V.34, verified a 16 KiB upload and a
32 KiB download, hung up, and repeated the test on a second call.

The 7.2.4 image also connected at 50,666 bps x2 against 86Box's digital
v90modem peer and transferred 5,000 bytes in each direction.
For that optional check, use the build instructions at the top of
[`pcm_call.cpp`](../tools/86box_call_smoke/pcm_call.cpp), then run
`pcm_call "$roms/courier724.rom" "$dsp" x2 out 5000`.

### USRobotics 561001 / 561002 PCI update

`docs/usrdl/5610-01-02.A.B_v5.22.66.exe` is the April 7, 2003 updater for
products `**561001` and `**561002`. Its installer configuration checks those
IDs with `ATI7`. The embedded DMF contains 7,429 Intel HEX records: the
ASCII bytes are shifted left one bit and stored in reverse order within each
1 KiB block. The extractor restores the original record order and checks
every record's length and checksum.

```sh
python3 -m courier_emu.usr5610 docs/usrdl/5610-01-02.A.B_v5.22.66.exe /tmp/5610-flash.bin
python3 -m courier_emu.usr5610 docs/usrdl/5610-01-02.A.B_v5.22.66.exe /tmp/5610-c52.bin --word-swap
```

The first output preserves the Intel HEX byte order. The second swaps each
16-bit word for inspection: it contains `U.S. Robotics 56K FAX INT V5.22.66`
and `320C52 Operating System`, and its startup code disassembles as TMS320C5x.
For example, the three 64 KiB banks at `0x10000`, `0x20000`, and `0x30000`
start with the same stub. It copies nine DSP words from program address
`800Ah` to data address `7B06h`, branches there, writes port `806Fh`, and
branches back into program address `8000h`. That is a lead for mapping the
board, not proof of the port's hardware function.

The updater supplies bytes at `0x04000–0x05fff` and `0x08000–0x3ffff`.
The flat outputs use `ff` as a placeholder for the two unprovided ranges,
not as a claim about the physical flash. This is **not a boot-tested ROM**:
we still need the board's reset and memory mapping and a hardware capture
or other source for the omitted contents. It is a separate target from the
80186-based Courier and Sportster models above.

Do not treat PDFs, INF files, installers, or extracted application files as
directly executable modem firmware. They remain with their source package as
context and may contain the actual payload in an embedded archive or updater.

The two `dumps/courier-board-21210-capture-*/courier-board.rom` files are
hardware captures, not distributable source firmware. They remain with the
experiments that produced them rather than being moved into this inventory.
