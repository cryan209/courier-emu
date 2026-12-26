#!/bin/zsh
# usage: run.sh <86Box source> <configured 86Box build> <ROM directory> [seconds]
# The ROM directory is the one above "roms". Needs a clang whose sanitizers work; Homebrew's llvm by default, or CLANG=<its directory>.
set -e
src=$1 build=$2 roms=$3 time=${4:-50} here=${0:A:h}
clang=${CLANG:-/opt/homebrew/opt/llvm/bin}
out=$(mktemp -d /tmp/courier-stress.XXXXXX)
make() { # the sanitizer, and its directory; the processors' code is not slowed down by thread checks
    local d=$out/$2 f=(-g -O2 -fno-omit-frame-pointer -I$src/src/include -I$build/src/include)
    mkdir $d
    for c in $src/src/plat/netsocket_posix.c $src/src/device/modem/modem_crypto.c; do $clang/clang $f -fsanitize=$1 -c $c -o $d/${c:t:r}.o & done
    for c in $here/stress.cpp $src/src/char/char_courier_board.cpp $src/src/char/char_courier_sip.cpp $src/src/char/courier/{courier,settings}.cpp; do
        $clang/clang++ -std=c++17 $f -fsanitize=$1 -c $c -o $d/${c:t:r}.o & done
    $clang/clang++ -std=c++17 $f $([[ $1 == thread ]] || print -- -fsanitize=$1) -c $src/src/char/courier/c5x_core.cpp -o $d/c5x_core.o &
    wait
    $clang/clang++ -fsanitize=$1 $d/*.o -o $d/stress
}
make thread thread & make address,undefined address & wait
for how in ${=HOW:-local sip hosts direct noise}; do
    for s in ${=SAN:-thread address}; do
        ( mkdir -p $out/$s-$how; $out/$s/stress $roms $out/$s-$how $how $time $([[ $s == thread ]] && print 15061 || print 15071) > $out/$s-$how.log 2>&1 && r=0 || r=$?
          print "$s $how: exit $r, $(grep -cE 'WARNING: ThreadSanitizer|ERROR: AddressSanitizer|runtime error' $out/$s-$how.log) reports; $(tail -1 $out/$s-$how.log)" ) &
    done
done
wait
print "logs: $out"
