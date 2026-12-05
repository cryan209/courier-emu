"""A first AT session with local I-Modem firmware and no phone line."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from .dte_framing import DEFAULT_DTE_FRAMING, DTE_FRAMINGS


def demo_replies(report: dict) -> list[str]:
    """Check replies from the guest, not text echoed by the terminal."""
    if report.get("status") != "instruction-limit" or report.get("error"):
        raise ValueError(f"emulation stopped: {report.get('error') or report.get('status')}")
    lines = [line.strip() for line in report.get("serial_a", "").splitlines()
             if line.strip()]
    if (len(lines) != 3 or lines[0] != "OK" or lines[-1] != "OK"
            or not lines[1].startswith("USRobotics Courier I-Modem")):
        raise ValueError("did not get the expected AT and ATI3 replies from the firmware")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="./courier quickstart",
        description="Boot your I-Modem firmware and check AT/ATI3 without a phone line.",
    )
    parser.add_argument("image", nargs="?", type=Path, default=Path("Ie030002.nac"),
                        help="path to your I-Modem Ie030002.nac (default: current directory)")
    parser.add_argument("--terminal", action="store_true",
                        help="open an interactive console instead of running the AT check")
    parser.add_argument("--dte-framing", choices=DTE_FRAMINGS,
                        default=DEFAULT_DTE_FRAMING,
                        help="terminal format (default: 8N1)")
    args = parser.parse_args(argv)
    if not args.image.is_file() or not os.access(args.image, os.R_OK):
        parser.error(f"cannot read {args.image}; supply your own I-Modem Ie030002.nac file")
    if args.image.suffix.lower() != ".nac":
        parser.error("quickstart expects I-Modem .nac firmware; see docs/3453-flash-boot.md for analogue Couriers")

    command = [sys.executable, "-m", "courier_emu", "isdn-run",
               str(args.image.resolve()), "--cpu-engine", "interpreter",
               "--no-flash-nvram", "--dte-framing", args.dte_framing]
    if args.terminal:
        print("Wait for [command port ready], then type AT and press Return. Ctrl-] exits.",
              file=sys.stderr, flush=True)
        os.execv(sys.executable, [*command, "--terminal"])

    try:
        result = subprocess.run(
            [*command, "--instructions", "32000000", "--send", "AT", "--send", "ATI3"],
            stdout=subprocess.PIPE, text=True,
        )
        if result.returncode:
            if result.stdout:
                try:
                    demo_replies(json.loads(result.stdout))
                except ValueError as exc:
                    print(f"courier quickstart: {exc}", file=sys.stderr)
            parser.exit(1, "courier quickstart: firmware run failed; check that this is the I-Modem Ie030002.nac.\n")
        first_ok, model, last_ok = demo_replies(json.loads(result.stdout))
    except (ValueError, OSError) as exc:
        parser.exit(1, f"courier quickstart: {exc}; check that this is the I-Modem Ie030002.nac.\n")
    print("AT", first_ok, "ATI3", model, last_ok, sep="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
