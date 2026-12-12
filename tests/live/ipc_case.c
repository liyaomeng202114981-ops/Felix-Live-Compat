// SPDX-License-Identifier: BSD-3-Clause
// Exercise the real Linux connector and lease handshake without a screen or GPU.
// Synthetic marker FDs are never passed to a graphics driver.
#include "unix_bridge.c"
#include "relay.h"
#include <assert.h>
#include <pthread.h>
#include <sys/mman.h>

struct source {
    struct gpu_call args;
    int server, peer;
    unsigned marker;
    char kind;
};

static void *push(void *opaque)
{
    struct source *s = opaque;
    int fd = memfd_create("dual-test", MFD_CLOEXEC);
    assert(fd >= 0 && write(fd, &s->marker, sizeof(s->marker)) == sizeof(s->marker));
    struct window_buffer frame = {.width=1920,.height=1080,.crop_width=1920,.crop_height=1080,.stride=7680};
    int status = 0;
    for (int i = 0; !status && i < 500; i++) {
        status = relay_frame(s->server, &s->peer, fd, s->kind, &frame);
        if (!status) usleep(1000);
    }
    assert(status == 1);
    close(fd);
    return NULL;
}

static void pop(struct source *s)
{
    int status = 1;
    for (int i = 0; status == 1 && i < 30; i++) status = next_frame(&s->args);
    assert(status == 0 && s->args.frame.crop_width == 1920 && s->args.frame.crop_height == 1080);
    Consumer *c = (Consumer *)(uintptr_t)s->args.context;
    unsigned received = 0;
    assert(pread(c->fd, &received, sizeof(received), 0) == sizeof(received));
    assert(received == s->marker);
    close(c->fd);
    c->fd = -1;
    const char done = LEASE_DONE;
    assert(send(c->socket, &done, 1, MSG_NOSIGNAL) == 1);
}

static void shutdown_lane(struct source *s)
{
    assert(close_consumer(&s->args) == 0);
    close(s->peer);
    close(s->server);
}

int main(void)
{
    char path[] = "/tmp/felix-channels-XXXXXX";
    assert(mkdtemp(path) && setenv("FELIX_WGC_AUTO_DIR", path, 1) == 0);
    assert(chdir(path) == 0 && mkdir("monitor", 0700)==0 && mkdir("window", 0700)==0);
    const char *names[] = {"monitor/0","monitor/1","window/37","window/38","window/39"};
    struct source sources[] = {
        {.args.source=GPU_SOURCE_FIRST_MONITOR,.kind='M'},
        {.args.source=GPU_SOURCE_FIRST_MONITOR+1,.kind='M'},
        {.args.source=GPU_SOURCE_MONITOR_PROXY|37,.kind='M'},
        {.args.source=GPU_SOURCE_MONITOR_PROXY|38,.kind='M'},
        {.args.source=39,.kind='F'},
    };
    struct gpu_call invalid = {.source=GPU_SOURCE_MONITOR_PROXY|GPU_SOURCE_FIRST_MONITOR|37};
    assert(open_consumer(&invalid) < 0);
    for (int i=0;i<5;i++) {
        struct source *s=&sources[i];
        char file[128];
        snprintf(file,sizeof(file),"%s/frames.sock", names[i]);
        assert(mkdir(names[i],0700)==0 && open_consumer(&s->args)==GPU_SOURCE_PENDING);
        s->peer=-1;
        s->server=relay_open(file);
        assert(s->server>=0 && open_consumer(&s->args)==0);
        Consumer *c=(Consumer *)(uintptr_t)s->args.context;
        assert(c->source_request==s->kind);
    }
    for (int round=0; round<24;round++) {
        if (round==12) {
            shutdown_lane(&sources[2]);
            // One live native monitor goes away and reappears. Never close the other.
            struct source *s=&sources[0];
            close(s->peer); close(s->server); s->peer=-1;
            assert(next_frame(&s->args)==GPU_SOURCE_DISCONNECTED);
            assert(close_consumer(&s->args)==0 && !s->args.context);
            const char *file="monitor/0/frames.sock";
            assert(!unlink(file));
            assert(open_consumer(&s->args)==GPU_SOURCE_PENDING);
            assert(sources[1].args.context);
            s->server=relay_open(file);
            assert(s->server>=0 && open_consumer(&s->args)==0);
            puts("RESULT disconnected, pending, reconnected independently");
        }
        pthread_t threads[5];
        for (int i=0;i<5;i++) {
            if (i==2 && round>=12) continue;
            sources[i].marker = (i+1)*10000+round;
            assert(!pthread_create(&threads[i],NULL,push,&sources[i]));
        }
        for (int i=4;i>=0;i--) {
            if (i==2 && round>=12) continue;
            pop(&sources[i]);
            assert(!pthread_join(threads[i],NULL));
        }
    }
    for (int i=0;i<5;i++) {
        if (i!=2) shutdown_lane(&sources[i]);
        char file[128];
        snprintf(file,sizeof(file),"%s/frames.sock",names[i]);
        assert(!unlink(file) && !rmdir(names[i]));
    }
    assert(!rmdir("monitor") && !rmdir("window") && !chdir("/") && !rmdir(path));
    puts("PASS 108/108 synthetic descriptor markers: two monitor slots, two monitor proxies and a window, remove one halfway");
    return 0;
}
