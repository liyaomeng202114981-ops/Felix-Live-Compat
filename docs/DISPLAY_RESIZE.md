# 双屏共享与窗口缩放 · 0008

2026-12-12 的开发版覆盖官方 Windows 客户端 `13.5.4.601858742`，运行环境为 GNOME Wayland 上的 Wine X11 驱动。保留 Ubuntu 的系统共享授权。现有 GitHub Release 内容不变。

## 两块屏幕如何分别使用

1. 在伴侣添加「全屏」。在伴侣里选择希望使用的显示器素材编号，在 Ubuntu 共享框中核对屏幕名称和缩略图后授权。两台同分辨率显示器也需要分别选择。
2. 保留第一路，添加另一个编号并授权另一块屏幕。若两条素材使用相同编号，使用「窗口」素材打开系统选择器，选屏幕页添加独立来源。可在画布上将两路素材左右排列。
3. 在 Dock 原图标右键选「管理显示器共享」。中断后可以只对目标素材重新授权或停止共享，保留其布局。重启后若已保存的素材没有画面，从这里恢复。每次授权串行进行，程序不会将旧的单屏授权复用于第二路。

`displays` 也支持命令行管理。下面的 `0` 表示素材「显示器 1」，与屏幕插口名称无关。将 `root` 指向正在运行的独立安装目录。

```bash
root="$HOME/Games/Felix-Live-Compat"
tool="$root/launcher/tools/felix_live.py"
/usr/bin/python3 -B "$tool" displays --root "$root" list
/usr/bin/python3 -B "$tool" displays --root "$root" retry --slot 0
/usr/bin/python3 -B "$tool" displays --root "$root" stop --slot 0
```

## 修改位置

- [采集调度](../src/wgc-compat/inapp.py)按场景区分原生显示器编号和代理素材。每路有自己的授权、数据通道和首帧确认。停止或取消后需用户主动重试，删除最后一处引用后释放流。
- [窗口处理](../src/wgc-compat/window_surface_state.py)按 PID 和窗口身份筛选窗口。跨屏时按当前工作区恢复偏离桌面的弹窗。边缘手柄按 Wine DPI 缩放，修正尺寸变化后仍按旧区域接收点击的问题。
- [拖动处理](../tools/ui_resize_preview.py)先让原按下事件继续投递，45 ms 后确认目标、焦点、按键和弹窗状态，再尝试获取指针。指针按 60 Hz 采样，中途调整尺寸的间隔至少 96 ms，松手立即提交最终尺寸。
- [首帧保护](../tools/ui-present/present.c)只在匹配到近期拖动尺寸时短暂检查新交换链的首次呈现。[Wine 补丁](../patches/wine/0080-win32u-Skip-outdated-live-resize-presents.patch)在指定客户端 GPU 子进程的非托管交换链返回 `VK_ERROR_OUT_OF_DATE_KHR` 且匹配 350 ms 内的尺寸时，跳过这一次无效复制。应用仍会收到原错误码。新层位于当前安装的 `payload/ui-present`，不做全局 Vulkan 注册。
- 独立安装由 [desktop.py](../tools/desktop.py) 和 [felix_live.py](../tools/felix_live.py) 管理。配套 [Suite 入口差异](../patches/suite/0008-live-entry.patch) 只适用于已有对应 `tools/suite.py` 的本地套件，记录了该版本的入口归组和组件清单调整。独立安装不应用此差异。

## 证据与局限

独立客户端在双 1080p 实体屏上完成了副屏预览、两路同时显示和跨屏拖动。下表来自另外一次私有 GNOME 会话，使用两路合成 DMA-BUF 信号与虚拟鼠标。[逐组数据和方法](resize-0008.json)

| 同一批手势 | 拖动修正 0006 | 首帧保护 0007 | 过期提交修正 0008 |
|---|---:|---:|---:|
| 快拖时出现近黑的次数 | 25/32 | 0/32 | 0/32 |
| 快拖松手到稳定的 P95 | 133.88 ms | 137.10 ms | 145.37 ms |
| 程序化缩放终点色标有效 | 400/400 | 400/400 | 400/400 |
| 设置弹窗在时限内显示稳定内容 | 8/8 | 8/8 | 7/8 |

0008 的快速与慢速拖动一共 6,054 个采样未见近黑。采样点相互关联，不能保证所有应用、显卡和物理显示器都不会闪黑。松手后的延迟仍有波动，设置弹窗有一次超时。本次未复测音频、录制或直播。

## 回退与复测

- 关闭伴侣后在安装根目录创建空文件 `.disable-live-resize`，下次启动会跳过本次拖动节奏与首帧保护。移走这个空文件即可恢复。使用独立启动器的 `--no-ui-resize` 可完全停用边缘辅助器。
- 完整回退前先退出伴侣。使用同一安装的备份成套恢复运行器、采集组件、脚本、注册项及原桌面入口。不同运行器的 Wine 模块不可混装。保留登录、素材、音频设备和网络设置。
- 编译步骤见[安装说明](INSTALL.md)。以下命令从源码根目录运行。窗口用例需要临时 X 服务器，禁止在日常桌面直接运行。若头文件位于解包的开发包中，设置 `XCB_INCLUDE` 指向其 `usr/include`。

```bash
/usr/bin/python3 -B -m unittest discover -s tests/live -q
env -u WAYLAND_DISPLAY -u DISPLAY -u DBUS_SESSION_BUS_ADDRESS \
  xvfb-run -a -s "-screen 0 1920x1080x24 -nolisten tcp" \
  sh -c 'FELIX_TEST_XVFB="$DISPLAY" /usr/bin/python3 -B -m unittest discover -s src/wgc-compat -q'
```
