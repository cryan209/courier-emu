#!/bin/sh
# Copy the library's sources, which are all 86Box needs, into 86Box:
#   vendor.sh 86BOX/src/char/courier
# The copies get 86Box's header, and say whose documents they refer to.
set -e
here=$(cd "$(dirname "$0")" && pwd)
to=$1

copy() { # FILE [TITLE]
    out=$to/$(basename "$1")
    {
        [ -z "$2" ] || cat <<EOF
/*
 * 86Box    A hypervisor and IBM PC system emulator that specializes in
 *          running old operating systems and software designed for IBM
 *          PC systems and compatibles from 1981 through fairly recent
 *          system designs based on the PCI bus.
 *
 *          This file is part of the 86Box distribution.
 *
 *          USRobotics Courier modem: $2.
 *
 * Authors: Cryan209
 *
 *          Copyright 2026 Cryan209.
 */
EOF
        sed 's#docs/\([a-z0-9.-]*\.md\)#CourierEmu, docs/\1#' "$1"
    } > "$out"
}

copy "$here/include/courieremulib.h"     "the interface of the library that runs it"
copy "$here/src/courier.cpp"             "its board"
copy "$here/src/amd_flash.hpp"           "the Megahertz cards' flash"
copy "$here/src/phone_cable.hpp"         "the Megahertz card's cable to a cellular telephone"
copy "$here/src/boot_block_flash.hpp"    "the 20 and 25 MHz models' flash"
copy "$here/src/dsp.hpp"                 "the signal processor's half of the board"
copy "$here/src/eb186.hpp"               "the 80C186EB's own peripherals"
copy "$here/src/eeprom.hpp"              "the settings EEPROM"
copy "$here/src/factory_settings.hpp"    "the settings of a new modem"
copy "$here/src/flash.hpp"               "the V.92 model's flash"
copy "$here/src/c25.hpp"                 "the 1991 HST model's signal processor"
copy "$here/src/hst_board.hpp"           "the 1991 HST model's board"
copy "$here/src/hst_codec.hpp"           "the 1991 HST model's signal processor and codec"
copy "$here/src/i186.hpp"                "the 80186's instructions"
copy "$here/src/i386.hpp"                "the I-modem's 80386's instructions"
copy "$here/src/ex386.hpp"               "the I-modem's 80386EX's own peripherals"
copy "$here/src/imodem.hpp"              "the I-modem's board"
copy "$here/src/isdn_board.hpp"          "the I-modem and its line"
copy "$here/src/isdn_controller.hpp"     "the I-modem's ISDN chip"
copy "$here/src/isdn_exchange.hpp"       "the network at the end of an ISDN line"
copy "$here/src/megahertz.hpp"           "the Megahertz cards' processor and what is around it"
copy "$here/src/megahertz_board.hpp"     "the Megahertz cards"
copy "$here/src/modem.hpp"               "what the interface needs of a board"
copy "$here/src/settings.cpp"            "its stored settings"
copy "$here/src/voice_level.hpp"         "the Sportster Vi's handset level"
copy "$here/src/voice_lpc.hpp"           "a check on the Sportster Vi's speech decoder"
copy "$here/src/voice_trace.hpp"         "what a test can see of the Sportster Vi's speech"
copy "$here/src/telephone.hpp"           "the tones of a telephone exchange"
for file in c5x_core.cpp c5x_core.h c5x_ops.ipp c5x_optable.ipp; do
    copy "$here/../native/$file"
done
