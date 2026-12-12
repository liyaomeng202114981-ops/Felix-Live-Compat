# 跨版本兼容策略

直播伴侣会自动升级，安装目录会变成 13.5.3.594779824 这类新目录。兼容层不能依赖某个版本目录，也不能把窗口标题和 UI 文案当成永久契约。

## 1. 安装目录只读，兼容层在目录之外

- 官方客户端只写入 prefix/pfx/drive_c/Program Files (x86)/webcast_mate/。
- payload/、runner/、launcher/ 由本项目管理，位于版本目录之外。
- 每次启动通过 WINEDLLOVERRIDES 和环境变量加载 payload，不修改 app.asar 或客户端版本目录。
- 客户端升级后运行 patch 刷新兼容层，保留 runner、prefix 和已安装客户端：

    python3 -B tools/felix_live.py patch --root ~/Games/Felix-Live-Compat

## 2. 启动时识别版本，未知版本不阻断

felix_live.py 扫描 webcast_mate/*/直播伴侣.exe，选择版本号最大的目录，并读取 launcher/compatibility.json：

- `ui-preview` 表示独立前缀已验证窗口行为和双屏预览，音画与开播仍需分开验收。详见[缩放验证](DISPLAY_RESIZE.md)。
- verified：该版本做过窗口/全屏采集验收。
- unverified：未登记，仍用通用锚点启动，日志标记 compat=unverified，不静默失败。
- manifest-missing：清单未铺开，继续启动并记录。

启动日志示例：

    Companion ready: pid=... app=13.5.3.594779824 compat=verified xid=...

版本探测只影响诊断和发布标记，不因官方升级直接拒绝启动。

## 3. 窗口锚点去文本化

旧 helper 依赖窗口标题完全等于 直播伴侣、选择器标题完全等于某一段文案、启动时只枚举一次窗口；这三点都会随版本失效。现在：

- 目标窗口：所有可见顶层 Chrome_WidgetWin_*，大于 700x400，选面积最大的一个，不再比较标题。
- 选择器：接受 compatibility.json 中 picker_labels 列表，新文案追加即可，不必改代码。
- 启动竞态：helper 每 200ms 重试，最长 10 分钟。
- 诊断：actions.log 记录 companion window found、window chooser observer ready、Ubuntu window chooser requested；能区分没找到窗口和没找到选择器。

## 4. Wine／Proton 层按版本重建

runner/files/lib/wine/x86_64-unix/winex11.so 是补丁构建，不是跨 Wine 版本通用的二进制。升级 runner 后必须重新应用补丁并编译，记录 sha256；没有对应构建时先回退已验证 runner，不要把旧 .so 塞进新版本。这一层解决黑块、白闪、最小尺寸和 _NET_WM_SYNC_REQUEST 呈现，不能替 CEF 提交新 surface。

## 5. 新版本验收清单

1. 启动，确认 app=<新版本> compat=unverified。
2. 添加直播画面 → 窗口，确认列表出现窗口。
3. 选择窗口，确认系统共享框、预览、取消/关闭清理。
4. 检查 actions.log 出现 window chooser observer ready 和 authorized window selected in companion。
5. 跑全屏采集、窗口采集和一次本地录制。
6. 通过后把版本写入 compatibility.json，状态改为 verified。

失败时先看 actions.log：只有 companion window unavailable 是目标窗口识别；有 ready 但没有 requested 是选择器标题/UIA 结构；有 requested 但没有 authorized 是代理/帧链路。

## 6. 边界

CEF 交互 resize 不提交新 surface 是客户端/CEF 层问题；Wine 补丁只能消除黑块和边缘伪影。选择器是应用内 UI，不是稳定公开 API，每次大版本升级仍应跑验收清单。
