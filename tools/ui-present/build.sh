#!/bin/bash
# SPDX-License-Identifier: BSD-3-Clause
set -eu
out="$(realpath -m -- "${1:?specify an output directory}")"
mkdir -p -- "$out"
cd "$(dirname "$0")"
umask 077
# XCB_INCLUDE optionally points to an unpacked usr/include folder.
inc=${XCB_INCLUDE:-/usr/include}
cc -std=gnu11 -fPIC -shared -fvisibility=hidden -O2 -Wall -Wextra -Werror \
   -I"$inc" -I/usr/include/xcb -Wl,-z,defs present.c -o "$out/libfelix-ui.so" \
   -pthread -lxcb -l:libxcb-damage.so.0
cp ui.json "$out/ui.json"
