# SPDX-License-Identifier: BSD-3-Clause
# Copyright 2026 Felix Li, with OpenAI Codex assistance.
"""An ephemeral resize hint for a matched X11 client. No frames or input data."""
import hashlib
import os
from pathlib import Path
import struct
import tempfile
import time


def verified_build(root):
    """Keep size and DPI assumptions local to the tested Electron build."""
    app = Path(root) / 'prefix/pfx/drive_c/Program Files (x86)/webcast_mate'
    versions = [p for p in app.iterdir() if (p / '直播伴侣.exe').is_file()]
    if len(versions) != 1 or versions[0].name != '13.5.4.601858742':
        return False
    manifest = versions[0] / 'manifest.json'
    exe = versions[0] / '直播伴侣.exe'
    return (exe.resolve(strict=True) == exe and manifest.resolve(strict=True) == manifest
            and hashlib.sha256(manifest.read_bytes()).hexdigest()
            == '914558e734ff99c14aaf53a48669f9a2d5e583620297a36a4c7c45e676ffd4bb')


def resize_supported(root):
    try:
        root = Path(root)
        if root.resolve(strict=True) != root or (root / '.disable-live-resize').exists():
            return False
        if root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
            return False
        marker = root / '.felix-live-compat'
        return (not marker.is_symlink() and marker.is_file()
                and marker.stat().st_uid == os.getuid() and marker.read_text().strip() == '1'
                and verified_build(root))
    except (OSError, TypeError, ValueError, RuntimeError):
        return False


def enable_resize_present(root, runtime, env):
    """Keep UI presentation separate from the media layer and session-local."""
    folder = root / 'payload/ui-present'
    try:
        ident = hashlib.sha256(os.fsencode(root)).hexdigest()[:16]
        if (not resize_supported(root)
                or runtime != Path(env['XDG_RUNTIME_DIR']) / ('felix-live-compat-' + ident)
                or runtime.resolve(strict=True) != runtime
                or runtime.stat().st_uid != os.getuid() or runtime.stat().st_mode & 0o077
                or ':' in str(folder) or not env.get('DISPLAY', '').startswith(':')):
            return
        for name in ('ui.json', 'libfelix-ui.so'):
            path = folder / name
            if (not path.is_file() or path.resolve(strict=True) != path
                    or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o022):
                return
        paths = env['VK_ADD_LAYER_PATH']
        layers = env['VK_INSTANCE_LAYERS']
    except (KeyError, ValueError, OSError, RuntimeError):
        return
    env.update(VK_ADD_LAYER_PATH=paths + ':' + str(folder),
               VK_INSTANCE_LAYERS=layers + ':VK_LAYER_FELIX_ui_present',
               FELIX_UI_RESIZE_HINT=str(runtime / 'ui-resize.sizes'))


def publish_size(owner, width, height):
    """Allow several outstanding sizes. Each record expires independently."""
    if not getattr(owner, 'live_resize', False) or not getattr(owner, 'args', None):
        return
    target = Path(owner.args.log).with_name('ui-resize.sizes')
    rec = struct.pack('<QII', time.monotonic_ns(), width, height)
    owner.recent_sizes = (rec, *getattr(owner, 'recent_sizes', ())[:3])
    name = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as f:
            name = f.name
            f.writelines(owner.recent_sizes)
        os.replace(name, target)
    except OSError:
        if name:
            try:
                os.unlink(name)
            except OSError:
                pass
