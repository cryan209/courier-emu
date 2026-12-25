#!/bin/sh
# Copy the library's sources, which are all 86Box needs, into 86Box:
#   vendor.sh 86BOX/src/char/courier
set -e
here=$(cd "$(dirname "$0")" && pwd)
cp "$here"/include/courieremulib.h "$here"/src/*.cpp "$here"/src/*.hpp \
   "$here"/../native/c5x_core.cpp "$here"/../native/c5x_core.h \
   "$here"/../native/c5x_ops.ipp "$here"/../native/c5x_optable.ipp "$1"
