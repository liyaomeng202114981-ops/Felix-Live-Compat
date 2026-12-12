// SPDX-License-Identifier: BSD-3-Clause
// Copyright 2026 Felix Li, with OpenAI Codex assistance.
// Loader dispatch adapted from src/wgc-compat/dmabuf/layer.c. No image hooks.
#define _GNU_SOURCE
#define VK_USE_PLATFORM_XLIB_KHR
#include <vulkan/vulkan.h>
#include <stdbool.h>
#include <fcntl.h>
#include <stdatomic.h>
#include <stdio.h>
#include <time.h>
#include <unistd.h>
#include <sys/stat.h>
#include <pthread.h>
#include <stdlib.h>
#include <string.h>
#include <vulkan/vk_layer.h>

typedef struct instance_info {
    VkInstance handle;
    PFN_vkGetInstanceProcAddr next;
    PFN_GetPhysicalDeviceProcAddr next_physical;
    struct instance_info *link;
} instance_info;

typedef struct device_info {
    VkDevice handle;
    PFN_vkGetDeviceProcAddr next;
    VkInstance instance;
    struct device_info *link;
} device_info;

static pthread_mutex_t mutex = PTHREAD_MUTEX_INITIALIZER;
static instance_info *instances;
static device_info *devices;

static void *dispatch(const void *handle)
{
    return handle ? *((void *const *)handle) : NULL;
}

static instance_info find_instance(const void *handle)
{
    instance_info copy = {0};
    pthread_mutex_lock(&mutex);
    for (const instance_info *i = instances; i; i = i->link)
        if (dispatch(handle) == dispatch(i->handle)) { copy = *i; break; }
    pthread_mutex_unlock(&mutex);
    return copy;
}

static device_info find_device(VkDevice handle)
{
    device_info copy = {0};
    pthread_mutex_lock(&mutex);
    for (const device_info *i = devices; i; i = i->link)
        if (handle == i->handle) { copy = *i; break; }
    pthread_mutex_unlock(&mutex);
    return copy;
}

typedef struct { VkInstance inst; VkSurfaceKHR handle; uint32_t window; } target;
typedef struct { VkDevice dev; VkSwapchainKHR handle; uint32_t window; int64_t until; } pending;
static target surfaces[128];
static pending first[128];

static VKAPI_ATTR VkResult VKAPI_CALL create_instance(const VkInstanceCreateInfo *info,
    const VkAllocationCallbacks *allocator, VkInstance *instance)
{
    const VkBaseInStructure *next = info->pNext;
    while (next && (next->sType != VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO ||
            ((const VkLayerInstanceCreateInfo *)next)->function != VK_LAYER_LINK_INFO)) next = next->pNext;
    if (!next) return VK_ERROR_INITIALIZATION_FAILED;

    VkLayerInstanceCreateInfo *chain = (VkLayerInstanceCreateInfo *)next;
    VkLayerInstanceLink *link = chain->u.pLayerInfo;
    instance_info *state = calloc(1, sizeof(*state));
    if (!state) return VK_ERROR_OUT_OF_HOST_MEMORY;
    state->next = link->pfnNextGetInstanceProcAddr;
    state->next_physical = link->pfnNextGetPhysicalDeviceProcAddr;
    const PFN_vkCreateInstance create = (PFN_vkCreateInstance)state->next(NULL, "vkCreateInstance");
    chain->u.pLayerInfo = link->pNext;
    const VkResult result = create ? create(info, allocator, instance) : VK_ERROR_INITIALIZATION_FAILED;
    if (result != VK_SUCCESS) { free(state); return result; }
    state->handle = *instance;
    pthread_mutex_lock(&mutex);
    state->link = instances;
    instances = state;
    pthread_mutex_unlock(&mutex);
    return result;
}

static VKAPI_ATTR void VKAPI_CALL destroy_instance(VkInstance instance, const VkAllocationCallbacks *allocator)
{
    const instance_info state = find_instance(instance);
    pthread_mutex_lock(&mutex);
    for (unsigned i = 0; i < 128; ++i)
        if (surfaces[i].inst == instance) surfaces[i] = (target){0};
    for (instance_info **i = &instances; *i; i = &(*i)->link) {
        instance_info *entry = *i;
        if (entry->handle != instance) continue;
        *i = entry->link;
        free(entry);
        break;
    }
    pthread_mutex_unlock(&mutex);
    ((PFN_vkDestroyInstance)state.next(instance, "vkDestroyInstance"))(instance, allocator);
}

static VKAPI_ATTR VkResult VKAPI_CALL create_device(VkPhysicalDevice physical,
    const VkDeviceCreateInfo *info, const VkAllocationCallbacks *allocator, VkDevice *device)
{
    instance_info instance = find_instance(physical);
    if (!instance.handle) return VK_ERROR_INITIALIZATION_FAILED;
    const VkBaseInStructure *next = info->pNext;
    while (next && (next->sType != VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO ||
            ((const VkLayerDeviceCreateInfo *)next)->function != VK_LAYER_LINK_INFO)) next = next->pNext;
    if (!next) return VK_ERROR_INITIALIZATION_FAILED;
    VkLayerDeviceCreateInfo *chain = (VkLayerDeviceCreateInfo *)next;
    VkLayerDeviceLink *link = chain->u.pLayerInfo;
    const PFN_vkCreateDevice create = (PFN_vkCreateDevice)
        link->pfnNextGetInstanceProcAddr(instance.handle, "vkCreateDevice");
    device_info *state = calloc(1, sizeof(*state));
    if (!create || !state) { free(state); return VK_ERROR_INITIALIZATION_FAILED; }
    state->next = link->pfnNextGetDeviceProcAddr;
    state->instance = instance.handle;
    chain->u.pLayerInfo = link->pNext;
    const VkResult result = create(physical, info, allocator, device);
    if (result != VK_SUCCESS) { free(state); return result; }
    state->handle = *device;
    pthread_mutex_lock(&mutex);
    state->link = devices;
    devices = state;
    pthread_mutex_unlock(&mutex);
    return result;
}

static VKAPI_ATTR void VKAPI_CALL destroy_device(VkDevice device, const VkAllocationCallbacks *allocator)
{
    device_info state = find_device(device);
    pthread_mutex_lock(&mutex);
    for (unsigned i = 0; i < 128; ++i)
        if (first[i].dev == device) first[i] = (pending){0};
    for (device_info **i = &devices; *i; i = &(*i)->link) {
        device_info *entry = *i;
        if (entry->handle != device) continue;
        *i = entry->link;
        free(entry);
        break;
    }
    pthread_mutex_unlock(&mutex);
    ((PFN_vkDestroyDevice)state.next(device, "vkDestroyDevice"))(device, allocator);
}

static int64_t now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

static pthread_once_t once = PTHREAD_ONCE_INIT;
static const char *hint;
static void get_target(void)
{
    const char *path = getenv("FELIX_UI_RESIZE_HINT");
    const char *display = getenv("DISPLAY");
    if (!path || *path != '/' || !display || *display != ':' || strchr(display, '/')) return;
    char argv[1024];
    int fd = open("/proc/self/cmdline", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return;
    ssize_t n = read(fd, argv, sizeof(argv));
    close(fd);
    if (n <= 0) return;
    char *end = memchr(argv, 0, n);
    if (!end || !memchr(end + 1, 0, argv + n - (end + 1))) return;
    char *basename = strrchr(argv, '\\');
    if (!strcmp(basename ? basename + 1 : argv, "直播伴侣.exe") &&
        !strcmp(end + 1, "--type=gpu-process")) hint = path;
}

typedef struct { int64_t when; uint32_t w, h; } size_hint;
_Static_assert(sizeof(size_hint) == 16, "size hint ABI");
static int64_t requested_until(VkExtent2D size)
{
    size_hint recent[4];
    int fd = open(hint, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK);
    if (fd < 0) return 0;
    struct stat st;
    ssize_t n = -1;
    if (!fstat(fd, &st) && S_ISREG(st.st_mode) && st.st_uid == getuid() &&
        !(st.st_mode & 077) && st.st_size > 0 && st.st_size <= (off_t)sizeof(recent) &&
        st.st_size % sizeof(size_hint) == 0)
        n = read(fd, recent, sizeof(recent));
    close(fd);
    if (n <= 0 || n != st.st_size) return 0;
    int64_t now = now_ns();
    for (size_t i = 0; i < (size_t)n / sizeof(*recent); i++)
        if (recent[i].when >= now - 350000000 && recent[i].when <= now &&
            recent[i].w == size.width && recent[i].h == size.height)
            return recent[i].when + 350000000;
    return 0;
}

/* One short-lived subscription per matching first present. Never read pixels,
 * use the app's X connection, wait on a device, or sleep for a fixed delay. */
#include "damage.h"

static VKAPI_ATTR VkResult VKAPI_CALL surface(VkInstance inst,
    const VkXlibSurfaceCreateInfoKHR *info, const VkAllocationCallbacks *a, VkSurfaceKHR *out)
{
    instance_info v = find_instance(inst);
    PFN_vkCreateXlibSurfaceKHR fn = (PFN_vkCreateXlibSurfaceKHR)v.next(inst, "vkCreateXlibSurfaceKHR");
    VkResult rc = fn(inst, info, a, out);
    if (rc != VK_SUCCESS) return rc;
    pthread_mutex_lock(&mutex);
    for (unsigned i = 0; i < 128; ++i)
        if (!surfaces[i].handle) {
            surfaces[i] = (target){inst, *out, info->window};
            break;
        }
    pthread_mutex_unlock(&mutex);
    return rc;
}

static VKAPI_ATTR void VKAPI_CALL drop_surface(VkInstance inst, VkSurfaceKHR s,
                                             const VkAllocationCallbacks *a)
{
    instance_info v = find_instance(inst);
    pthread_mutex_lock(&mutex);
    for (unsigned i = 0; i < 128; ++i)
        if (surfaces[i].inst == inst && surfaces[i].handle == s) surfaces[i] = (target){0};
    pthread_mutex_unlock(&mutex);
    ((PFN_vkDestroySurfaceKHR)v.next(inst, "vkDestroySurfaceKHR"))(inst, s, a);
}

static VKAPI_ATTR VkResult VKAPI_CALL swapchain(VkDevice dev, const VkSwapchainCreateInfoKHR *info,
                                               const VkAllocationCallbacks *a, VkSwapchainKHR *out)
{
    device_info v = find_device(dev);
    PFN_vkCreateSwapchainKHR fn = (PFN_vkCreateSwapchainKHR)v.next(dev, "vkCreateSwapchainKHR");
    VkResult rc = fn(dev, info, a, out);
    if (rc != VK_SUCCESS) return rc;
    int64_t until = requested_until(info->imageExtent);
    if (!until) return rc;
    pthread_mutex_lock(&mutex);
    uint32_t win = 0;
    for (unsigned i = 0; i < 128; ++i)
        if (surfaces[i].inst == v.instance && surfaces[i].handle == info->surface) {
            win = surfaces[i].window;
            break;
        }
    if (win)
        for (unsigned i = 0; i < 128; ++i)
            if (!first[i].handle) {
                first[i] = (pending){dev, *out, win, until};
                break;
            }
    pthread_mutex_unlock(&mutex);
    return rc;
}

/* Must hold mutex. Consume once, including a batched present or an error. */
static uint32_t take(VkDevice dev, VkSwapchainKHR chain)
{
    for (unsigned i = 0; i < 128; ++i)
        if (first[i].dev == dev && first[i].handle == chain) {
            uint32_t win = first[i].until >= now_ns() ? first[i].window : 0;
            first[i] = (pending){0};
            return win;
        }
    return 0;
}

static VKAPI_ATTR void VKAPI_CALL drop_chain(VkDevice dev, VkSwapchainKHR chain,
                                           const VkAllocationCallbacks *a)
{
    device_info v = find_device(dev);
    pthread_mutex_lock(&mutex);
    take(dev, chain);
    pthread_mutex_unlock(&mutex);
    ((PFN_vkDestroySwapchainKHR)v.next(dev, "vkDestroySwapchainKHR"))(dev, chain, a);
}

static VKAPI_ATTR VkResult VKAPI_CALL present(VkQueue queue, const VkPresentInfoKHR *info)
{
    device_info v = {0};
    uint32_t win = 0;
    pthread_mutex_lock(&mutex);
    for (const device_info *d = devices; d; d = d->link)
        if (dispatch(queue) == dispatch(d->handle)) { v = *d; break; }
    for (unsigned i = 0; i < info->swapchainCount; ++i)
        win = take(v.handle, info->pSwapchains[i]);
    pthread_mutex_unlock(&mutex);
    if (!v.next) return VK_ERROR_INITIALIZATION_FAILED;
    PFN_vkQueuePresentKHR fn = (PFN_vkQueuePresentKHR)v.next(v.handle, "vkQueuePresentKHR");
    if (!win || info->swapchainCount != 1) return fn(queue, info);
    uint32_t damage = begin_watch(win);
    VkResult rc = fn(queue, info);
    if (damage) end_watch(win, damage, rc == VK_SUCCESS || rc == VK_SUBOPTIMAL_KHR);
    return rc;
}

static PFN_vkVoidFunction intercept(const char *name, PFN_vkVoidFunction fn, bool inst)
{
    pthread_once(&once, get_target);
    if (!hint || !fn) return fn;
    if (inst && !strcmp(name, "vkCreateXlibSurfaceKHR")) return (PFN_vkVoidFunction)surface;
    if (inst && !strcmp(name, "vkDestroySurfaceKHR")) return (PFN_vkVoidFunction)drop_surface;
    if (!strcmp(name, "vkCreateSwapchainKHR")) return (PFN_vkVoidFunction)swapchain;
    if (!strcmp(name, "vkDestroySwapchainKHR")) return (PFN_vkVoidFunction)drop_chain;
    if (!strcmp(name, "vkQueuePresentKHR")) return (PFN_vkVoidFunction)present;
    return fn;
}

static VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL gdpa(VkDevice device, const char *name);
static VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL gipa(VkInstance instance, const char *name);

static PFN_vkVoidFunction dispatch_device(const char *name)
{
    if (!strcmp(name, "vkGetDeviceProcAddr")) return (PFN_vkVoidFunction)gdpa;
    if (!strcmp(name, "vkDestroyDevice")) return (PFN_vkVoidFunction)destroy_device;
    return NULL;
}

static VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL gdpa(VkDevice device, const char *name)
{
    PFN_vkVoidFunction local = dispatch_device(name);
    if (local) return local;
    device_info state = find_device(device);
    return intercept(name, state.next ? state.next(device, name) : NULL, false);
}

static VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL gipa(VkInstance instance, const char *name)
{
    if (!strcmp(name, "vkGetInstanceProcAddr")) return (PFN_vkVoidFunction)gipa;
    if (!strcmp(name, "vkCreateInstance")) return (PFN_vkVoidFunction)create_instance;
    if (!instance) return NULL;
    if (!strcmp(name, "vkDestroyInstance")) return (PFN_vkVoidFunction)destroy_instance;
    if (!strcmp(name, "vkCreateDevice")) return (PFN_vkVoidFunction)create_device;
    PFN_vkVoidFunction local = dispatch_device(name);
    if (local) return local;
    instance_info state = find_instance(instance);
    return intercept(name, state.next ? state.next(instance, name) : NULL, true);
}

static VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL physical_gipa(VkInstance instance, const char *name)
{
    const instance_info state = find_instance(instance);
    return state.next_physical ? state.next_physical(instance, name) : NULL;
}

__attribute__((visibility("default")))
VKAPI_ATTR VkResult VKAPI_CALL vkNegotiateLoaderLayerInterfaceVersion(VkNegotiateLayerInterface *info)
{
    if (info->loaderLayerInterfaceVersion < 2) return VK_ERROR_INITIALIZATION_FAILED;
    info->loaderLayerInterfaceVersion = 2;
    info->pfnGetInstanceProcAddr = gipa;
    info->pfnGetDeviceProcAddr = gdpa;
    info->pfnGetPhysicalDeviceProcAddr = physical_gipa;
    return VK_SUCCESS;
}
