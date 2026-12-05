// SPDX-License-Identifier: BSD-3-Clause
#pragma once
#include <cstdio>
#include <cstdarg>
#include <cstdlib>
#include <windows.h>

namespace wgc {
inline void dbg(const char *fmt, ...) {
    if (!GetEnvironmentVariableW(L"FELIX_WGC_DEBUG", nullptr, 0)) return;
    char path[1100];
    const char *explicit_path = getenv("FELIX_WGC_DBG_FILE");
    if (explicit_path && *explicit_path) {
        snprintf(path, sizeof(path), "%s", explicit_path);
    } else {
        const char *rt = getenv("RUNTIME_DIRECTORY");
        if (!rt || !*rt) return;
        snprintf(path, sizeof(path), "%s/wgc-dbg.log", rt);
    }
    char buffer[256];
    va_list ap;
    va_start(ap, fmt);
    int len = vsnprintf(buffer, sizeof(buffer) - 1, fmt, ap);
    va_end(ap);
    if (len < 0) return;
    if (len > (int)sizeof(buffer) - 1) len = sizeof(buffer) - 1;
    FILE *file = fopen(path, "a");
    if (!file) return;
    fprintf(file, "FELIXDBG %s\n", buffer);
    fflush(file);
    fclose(file);
}

// Format a GUID/UUID as a short stable hex prefix for compact diagnostics.
inline void dbg_guid(char out[9], const GUID &g) {
    snprintf(out, 9, "%08lx", (unsigned long)g.Data1);
}
}
