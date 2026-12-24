#!/usr/bin/env python3
"""Build an optional Clang profile-guided C5x library; never alter .build.

Train an instrumented library using COURIER_C5X_LIBRARY and
LLVM_PROFILE_FILE, merge the raw profiles with the matching llvm-profdata,
then build a profile-optimized library from the same source/compiler.
"""
import argparse
import os
from pathlib import Path
import shlex
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("baseline", "generate", "use"))
    parser.add_argument("output", type=Path, help="explicit output library")
    parser.add_argument("--profile", type=Path, help="merged .profdata for use")
    parser.add_argument("--direct-flags", action="store_true",
                        help="experimental direct packing of one-bit XC flags")
    args = parser.parse_args()
    if (args.mode == "use") != (args.profile is not None):
        parser.error("--profile is required only in use mode")
    if args.profile is not None and not args.profile.is_file():
        parser.error("merged profile does not exist")
    root = Path(__file__).resolve().parents[1]
    output = args.output.resolve()
    if output == (root / ".build" / "libcourier_c5x.dylib").resolve() or output == (root / ".build" / "libcourier_c5x.so").resolve():
        parser.error("choose a separate experimental output library")
    if output.exists():
        parser.error("output already exists; choose a new filename")
    output.parent.mkdir(parents=True, exist_ok=True)
    command = [*shlex.split(os.environ.get("CXX") or "clang++"),
               "-std=c++17", "-O3", "-fno-semantic-interposition"]
    command += ["-dynamiclib"] if sys.platform == "darwin" else ["-shared", "-fPIC"]
    if args.direct_flags:
        command.append("-DCOURIER_C5X_DIRECT_FLAGS")
    if args.mode == "generate":
        command.append("-fprofile-instr-generate")
    elif args.mode == "use":
        command += [f"-fprofile-instr-use={args.profile.resolve()}",
                    "-Werror=profile-instr-out-of-date",
                    "-Werror=profile-instr-unprofiled"]
    command += [str(root / "native" / name)
                for name in ("c5x_core.cpp", "c5x_capi.cpp")]
    command += ["-o", str(output)]
    subprocess.run(command, check=True)
    print(output)


if __name__ == "__main__":
    main()
