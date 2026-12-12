# SPDX-License-Identifier: BSD-3-Clause
"""Compile only 0008's added Wine lines into a no-display, no-Vulkan logic test."""
from pathlib import Path
import struct
import subprocess
import tempfile
import time
import unittest

patch = Path(__file__).resolve().parents[2]/'patches/wine/0080-win32u-Skip-outdated-live-resize-presents.patch'


class DiscardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = cls.enterClassContext(tempfile.TemporaryDirectory())
        cls.base = Path(tmp)
        additions = ''.join(line[1:] for line in patch.read_text().splitlines(True)
                            if line.startswith('+') and not line.startswith('+++'))
        guard, check = additions.split('        if (!swapchain->managed && swapchain_res')
        code = r"""
#define _GNU_SOURCE
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <unistd.h>
#include <stdio.h>
#include <fcntl.h>
#include <vulkan/vulkan.h>
#define TRUE 1
#define FALSE 0
typedef int BOOL;
static int fixture_open(const char *name, int flags) {
    return open(strcmp(name, "/proc/self/cmdline") ? name : "./arguments", flags);
}
#define open fixture_open
""" + guard + """
int main(int argc, char **argv) {
    if (argc != 3) return 2;
    struct state {int managed; VkExtent2D extents;} s = {atoi(argv[1]), {1280, 742}};
    struct state *swapchain = &s;
    VkResult swapchain_res = atoi(argv[2]);
    for (int i=0; i<1; i++) {
        if (!swapchain->managed && swapchain_res""" + check + """
        return 0;
    }
    return 1;
}
"""
        cls.exe = cls.base/'guard'
        subprocess.run(['cc', '-x', 'c', '-std=gnu11', '-O2', '-Wall', '-Werror',
                        '-', '-o', cls.exe], input=code.encode(), check=True)

    def setUp(self):
        self.hint = self.base/'hint'
        self.hint.unlink(missing_ok=True)
        self.skips = self.base/'hint.skips'
        self.skips.unlink(missing_ok=True)
        self.argv = self.base/'arguments'
        self.argv.write_bytes('C:\\Test\\直播伴侣.exe\0--type=gpu-process\0'.encode())

    def put(self, delta=0, height=742):
        self.hint.write_bytes(struct.pack('<QII', time.monotonic_ns()+delta,1280,height))
        self.hint.chmod(0o600)

    def result(self, managed=0, status=-1000001004, enabled=True):
        env = {'FELIX_UI_RESIZE_HINT':str(self.hint)} if enabled else {}
        return subprocess.run([self.exe,str(managed),str(status)], cwd=self.base,
                              env=env, timeout=2).returncode

    def test_only_stale_unmanaged(self):
        self.put()
        self.assertEqual(self.result(), 1)
        self.assertFalse(self.skips.exists())
        for status in [0, 1000001003, -4]:
            self.assertEqual(self.result(status=status), 0)
        self.assertEqual(self.result(managed=1), 0)
        self.assertEqual(self.result(enabled=False), 0)
        self.skips.touch(mode=0o600)
        self.put()
        self.assertEqual(self.result(), 1)
        self.assertEqual(self.skips.read_bytes(), b'+')

    def test_ignore_invalid_hint(self):
        self.assertEqual(self.result(), 0)
        for delta in (-500000000, 1000000000):
            self.put(delta)
            self.assertEqual(self.result(), 0)
        self.put(height=740)
        self.assertEqual(self.result(), 0)
        self.put()
        self.hint.chmod(0o644)
        self.assertEqual(self.result(), 0)
        self.hint.unlink()
        self.hint.symlink_to(self.argv)
        self.assertEqual(self.result(), 0)

    def test_non_gpu_clients(self):
        self.put()
        for arg in ('another.exe\0--type=gpu-process\0', '直播伴侣.exe\0--type=renderer\0',
                    '直播伴侣.exe\0--type=gpu-process'):
            self.argv.write_bytes(arg.encode())
            self.assertEqual(self.result(), 0)
