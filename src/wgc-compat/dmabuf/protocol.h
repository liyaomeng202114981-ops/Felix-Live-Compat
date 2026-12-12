// SPDX-License-Identifier: BSD-3-Clause
// Copyright 2026 Felix Li, with OpenAI Codex assistance.
#pragma once
#include <stdint.h>

struct window_buffer {
    uint32_t width, height, x, y, crop_width, crop_height;
    uint32_t stride, offset;
    uint64_t modifier;
};

enum { GPU_CONNECT, GPU_NEXT, GPU_COPY, GPU_CLOSE };
enum { WINDOW_REQUEST = 'F', MONITOR_REQUEST = 'M', LEASE_DONE = 'D', LEASE_FAILED = 'X' };
/* In-app authorizations use distinct source IDs.  Monitor IDs are kept in a
 * high range so the existing window IDs (3 and up) remain compatible. */
enum { GPU_SOURCE_STATIC, GPU_SOURCE_WINDOW, GPU_SOURCE_MONITOR, GPU_SOURCE_FIRST_WINDOW };
/* A monitor chosen via the single-source portal uses its own proxy HWND
 * and token, independent of the companion's native HMONITOR slots. */
enum { GPU_SOURCE_FIRST_MONITOR = 0x40000000u,
       GPU_SOURCE_MONITOR_PROXY = 0x80000000u };
static inline int proxy_token_valid(uint32_t token)
{
    return token >= GPU_SOURCE_FIRST_WINDOW && token < GPU_SOURCE_FIRST_MONITOR;
}
enum { GPU_SOURCE_PENDING = 2, GPU_SOURCE_DISCONNECTED = 3 };

struct gpu_timing {
    uint64_t acquire_ns, import_ns, submit_ns, fence_ns, render_ns;
    uint32_t render_measured;
};

struct gpu_call {
    uint64_t context;
    struct window_buffer frame;
    uint64_t image;
    uint32_t layout, family, index, width, height;
    uint32_t trace;
    struct gpu_timing timing;
    uint32_t source;
};

#ifdef __cplusplus
static_assert(sizeof(struct window_buffer) == 40 && sizeof(struct gpu_call) == 136);
#else
_Static_assert(sizeof(struct window_buffer) == 40 && sizeof(struct gpu_call) == 136, "GPU bridge ABI");
#endif
