// SPDX-License-Identifier: BSD-3-Clause
// Copyright 2026 Felix Li, with OpenAI Codex assistance.
#include <poll.h>
#include <xcb/xcb.h>
#include <xcb/xcbext.h>
#include <xcb/damage.h>

/* Independent local X connection. Contention/reentry bypasses the watch.
 * No lifetime mutex is held across Vulkan, XCB or a blocking poll. */
static atomic_flag busy = ATOMIC_FLAG_INIT;
static xcb_connection_t *conn;
static int event_id;
static bool tried;

static void setup(void)
{
    tried = true;
    conn = xcb_connect(NULL, NULL);
    if (xcb_connection_has_error(conn)) return;
    const xcb_query_extension_reply_t *ext = xcb_get_extension_data(conn, &xcb_damage_id);
    if (!ext || !ext->present) return;
    xcb_damage_query_version_reply_t *reply =
        xcb_damage_query_version_reply(conn, xcb_damage_query_version(conn, 1, 1), NULL);
    if (reply) event_id = ext->first_event + XCB_DAMAGE_NOTIFY;
    free(reply);
}

__attribute__((destructor)) static void disconnect_watch(void)
{
    if (!atomic_flag_test_and_set(&busy)) {
        if (conn) xcb_disconnect(conn);
        conn = NULL;
        atomic_flag_clear(&busy);
    }
}

static bool readable(int64_t deadline)
{
    int64_t time_left = deadline - now_ns();
    if (time_left <= 0 || xcb_connection_has_error(conn)) return false;
    struct pollfd fd = {.fd = xcb_get_file_descriptor(conn), .events = POLLIN};
    struct timespec delay = {.tv_nsec = time_left};
    return ppoll(&fd, 1, &delay, NULL) > 0 && (fd.revents & POLLIN);
}

static void release_watch(uint32_t id)
{
    if (id) {
        xcb_damage_destroy(conn, id);
        xcb_flush(conn);
    }
    atomic_flag_clear(&busy);
}

static bool matches(const xcb_generic_event_t *ev, uint32_t id, uint32_t window)
{
    if ((ev->response_type & 0x7f) != event_id) return false;
    const xcb_damage_notify_event_t *damage = (const void *)ev;
    return damage->damage == id && damage->drawable == window;
}

static uint32_t begin_watch(uint32_t window)
{
    if (!window || atomic_flag_test_and_set(&busy)) return 0;
    if (!tried) setup();
    if (!event_id || xcb_connection_has_error(conn)) {
        release_watch(0);
        return 0;
    }
    uint32_t id = xcb_generate_id(conn);
    if (!id || id == UINT32_MAX) { release_watch(0); return 0; }
    int64_t deadline = now_ns() + 2000000;
    xcb_damage_create(conn, id, window, XCB_DAMAGE_REPORT_LEVEL_RAW_RECTANGLES);
    /* A round trip to drain initial damage and reject a vanished drawable. */
    unsigned seq = xcb_get_geometry(conn, window).sequence;
    xcb_flush(conn);
    void *reply = NULL;
    xcb_generic_error_t *error = NULL;
    while (!xcb_poll_for_reply(conn, seq, &reply, &error)) {
        if (!readable(deadline)) {
            xcb_discard_reply(conn, seq);
            release_watch(id);
            return 0;
        }
    }
    bool ok = reply && !error;
    free(reply);
    free(error);
    xcb_generic_event_t *ev;
    while ((ev = xcb_poll_for_event(conn))) {
        if (!ev->response_type) ok = false;
        free(ev);
        if (now_ns() >= deadline) { ok = false; break; }
    }
    if (!ok) { release_watch(id); return 0; }
    return id;
}

static void end_watch(uint32_t window, uint32_t id, bool success)
{
    int64_t start = now_ns(), deadline = start + 4000000;
    bool hit = false;
    if (success) do {
        xcb_generic_event_t *ev;
        while ((ev = xcb_poll_for_event(conn))) {
            hit = matches(ev, id, window);
            free(ev);
            if (hit || now_ns() >= deadline) break;
        }
    } while (!hit && readable(deadline));
    release_watch(id);
    /* Optional lab counters. Caller must provision a private regular file.
     * No HWNDs, PIDs, titles, coordinates or pixel reads. */
    char path[1024];
    if (snprintf(path, sizeof(path), "%s.timings", hint) >= (int)sizeof(path)) return;
    int fd = open(path, O_WRONLY | O_APPEND | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0) return;
    struct stat st;
    if (!fstat(fd, &st) && S_ISREG(st.st_mode) && st.st_uid == getuid() && !(st.st_mode & 077))
        dprintf(fd, "%d %ld\n", success ? (int)hit : -1, (long)((now_ns() - start) / 1000));
    close(fd);
}
