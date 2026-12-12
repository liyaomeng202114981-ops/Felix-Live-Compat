// SPDX-License-Identifier: BSD-3-Clause
// Offline tests only. All Vulkan handles are local sentinels. No display calls.
#include "present.c"
#include <assert.h>

static unsigned forwards;
static VkResult status;
static VkResult VKAPI_CALL downstream(VkQueue q, const VkPresentInfoKHR *info)
{
    assert(q && info);
    /* Reentry is allowed. Never hold the registry mutex over a dispatch. */
    assert(!pthread_mutex_trylock(&mutex));
    pthread_mutex_unlock(&mutex);
    ++forwards;
    return status;
}

static PFN_vkVoidFunction VKAPI_CALL lookup(VkDevice dev, const char *op)
{
    assert(dev && !strcmp(op, "vkQueuePresentKHR"));
    return (PFN_vkVoidFunction)downstream;
}

static void selection(void)
{
    VkExtent2D want = {1344,760};
    assert(!requested_until(want));
    int64_t now = now_ns();
    size_hint rows[] = {
        {now - 500000000,1344,760}, {now + 1000000000,1344,760},
        {now,1344,761}, {now,1343,760},
    };
    int fd = open(hint, O_CREAT | O_EXCL | O_WRONLY, 0600);
    assert(fd >= 0 && write(fd, rows, sizeof(rows)) == sizeof(rows));
    assert(!requested_until(want));
    rows[3] = (size_hint){now_ns(),1344,760};
    assert(pwrite(fd, rows, sizeof(rows), 0) == sizeof(rows));
    assert(requested_until(want) == rows[3].when + 350000000);
    assert(!fchmod(fd, 0644) && !requested_until(want));
    assert(!fchmod(fd, 0600) && !ftruncate(fd, 63) && !requested_until(want));
    assert(!ftruncate(fd, 80) && !requested_until(want));
    close(fd);
}

static void event_identity(void)
{
    event_id = 91;
    xcb_generic_event_t ev = {0};
    xcb_damage_notify_event_t *e = (void *)&ev;
    e->response_type = event_id;
    e->damage = 105;
    e->drawable = 81;
    assert(matches(&ev, 105, 81));
    assert(!matches(&ev, 104, 81) && !matches(&ev, 105, 80));
    e->response_type = 0;
    assert(!matches(&ev, 105, 81));
    assert(!readable(now_ns() - 1));
    assert(!atomic_flag_test_and_set(&busy));
    assert(!begin_watch(81));  // A competing queue never waits for this one.
    atomic_flag_clear(&busy);
    event_id = 0;
    tried = true;              // Simulate a server without DAMAGE.
    assert(!begin_watch(81));
}

static void retirement(void)
{
    void *key = &key, *key2 = &key2;
    VkDevice dev = (void *)&key, other = (void *)&key2;
    VkQueue queue = (void *)&key;
    device_info state = {.handle = dev, .next = lookup};
    devices = &state;
    VkSwapchainKHR chains[] = {(VkSwapchainKHR)42, (VkSwapchainKHR)43};
    first[0] = (pending){dev, chains[0], 44, now_ns() + 350000000};
    assert(!take(other, chains[0]));
    assert(!take(dev, chains[1]));
    assert(take(dev, chains[0]) == 44 && !take(dev, chains[0]));
    first[0] = (pending){dev, chains[0], 44, now_ns() - 1};
    assert(!take(dev, chains[0]) && !first[0].handle);
    VkPresentInfoKHR info = {.swapchainCount = 2, .pSwapchains = chains};
    for (unsigned i = 0; i < 2; ++i)
        first[i] = (pending){dev, chains[i], 44+i, now_ns()+350000000};
    status = VK_ERROR_OUT_OF_DATE_KHR;
    assert(present(queue, &info) == status && forwards == 1);
    assert(!first[0].handle && !first[1].handle);
    first[0] = (pending){dev, chains[0], 44, now_ns()+350000000};
    info.swapchainCount = 1;
    assert(present(queue, &info) == status && forwards == 2 && !first[0].handle);
    status = VK_SUCCESS;
    assert(present(queue, &info) == status && forwards == 3);
    devices = NULL;
}

int main(int argc, char **argv)
{
    assert(argc == 2);
    PFN_vkVoidFunction orig = (PFN_vkVoidFunction)downstream;
    assert(intercept("vkQueuePresentKHR", orig, false) == orig && !hint);
    hint = argv[1];
    assert(!intercept("vkQueuePresentKHR", NULL, false));
    assert(intercept("vkCreateImage", orig, false) == orig);
    assert(intercept("vkQueuePresentKHR", orig, false) == (PFN_vkVoidFunction)present);
    selection();
    event_identity();
    retirement();
    return 0;
}
