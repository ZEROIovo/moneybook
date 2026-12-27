# DeskBox 技术简报 —— 作为 MoneyBook「文件中转」悬浮窗参考

- 调研对象：<https://github.com/Tianyu199509/DeskBox>，main @ `b0adc5e`（release/1.6.5，2026-12-23）
- 调研方式：浅克隆后读源码（`src/DeskBox`、`native`、`docs`），未运行、未改动任何代码
- 对应 MoneyBook 现状：`filepanel.py`、`main.py`、ADR-011（PySide6 独立进程）、`MoneyBook.spec`、`scripts/probes/*`

---

## 0. 结论（先看这段）

| 问题 | 结论 |
| --- | --- |
| 能不能当实现参考 | **能，但只能当「Windows 浮窗 + 拖放」的工程经验参考，不能抄代码** |
| 技术栈是否相近 | **不相近**：DeskBox 是 C# / WinUI 3 / .NET 10 Native AOT + Rust，MoneyBook 是 Python / Flet + PySide6，零代码复用 |
| 它有没有「文件中转小窗」这个功能 | **没有**。最接近的是「文件格子」：从资源管理器/微信/浏览器拖入即导入到真实文件夹，也可以拖出 |
| 它的窗口是不是常驻置顶 | **默认不是**。默认「贴桌面层」（在普通应用窗口**下面**），只在临时唤起时脉冲置顶。**这点与 MoneyBook 需求（常驻置顶）相反，不能照搬** |
| 许可证能否兼容 | **GPL-3.0-only + 商业双授权**。MoneyBook 根目录没有 LICENSE（只有第三方 `LICENSES/` 与 Qt 的 LGPL 声明），若产品要闭源，**任何源代码拷贝都不行**，只能参考事实性 API 用法 |
| 规模是否匹配 | **严重不匹配**：105.8 万行 C#（2506 个文件）+ 2.8 万行 XAML + 2.3 万行 Rust；仅「窗口 + 拖放 + 层级」相关子集就约 3.4 万行。MoneyBook 现在约 2000 行 |
| 建议 | 只读参考（本次已完成），提炼出 **8 条可落地清单**（见 §3.2），其余全部不采纳 |

一句话：**ADR-011 选 PySide6 独立进程的方向是对的，DeskBox 恰好从反面证实了「别用页面内 overlay 假装浮窗」；但它的置顶模型、业务模型、IPC 和代码体量都不适合搬过来。**

---

## 1. 项目是什么

**DeskBox** 是一款 Windows 10/11 的桌面整理工具（定位是开源的 Stardock Fences 替代品）：在桌面上放一层「格子」（widget），格子背后是**真实文件夹**（不做私有数据库搬运），并附带一批效率组件。本地优先、不强制联网、不要求账号。

### 1.1 技术栈

| 层 | 技术 |
| --- | --- |
| UI | C# + **WinUI 3**（`Microsoft.UI.Xaml.Window`，非 WPF/UWP） |
| 运行时 | **.NET 10 Full Native AOT**，Windows App SDK **2.7**，目标 `net10.0-windows10.0.22621.0`，最低 Win10 19041 |
| 原生层 | **Rust**（`native/` 5 个 crate：`deskbox-native`、`deskbox-thumbnail-proxy`、`deskbox-shell-ext`、`deskbox-uiaccess`、`deskbox-audio-session-fixture`）+ QuickJS 沙箱 |
| 架构 | x64 / ARM64；Direct（Inno Setup，Authenticode 签名）+ Microsoft Store（MSIX）双分发 |
| 状态 | 仓库 111 MB，最新 1.6.5，CHANGELOG 63 个版本条目，GPL-3.0-only + 商业双授权 |

### 1.2 主要功能（与悬浮窗相关的部分已加粗）

1. **文件格子**：真实文件夹映射 / 托管存储（复制优先、校验后再提交，**从不自动删源**）；**多来源拖入拖出**（资源管理器、微信、浏览器，含远程 URL 下载）；文件堆叠、格子组（标签页）、桌面自动整理（规则路由 + 撤销）。
2. 效率组件：全局搜索 `Alt+D`（接 Everything）、剪贴板历史 `Alt+V`（含 OCR、DPAPI 加密）、待办 / 随记、Glance 日期农历、天气、媒体控制。
3. 自定义格子生态：声明式 `manifest.json` 原生渲染（无 WebView）+ QuickJS 沙箱 + 权限门 + Widget Studio。
4. 胶囊模式 / 全局唤醒（`F7`、双击 Ctrl、`Alt+Space`）、Mica / Acrylic 材质、**按显示器硬件身份记忆多屏布局**。
5. 托盘常驻、开机自启、自动更新、备份/恢复（含 WebDAV）。

> 注意：DeskBox **没有主窗口**。托盘图标就是生命周期根，所有格子都是独立顶层窗口。

---

## 2. 悬浮窗是怎么实现的

### 2.1 窗口类型与创建

- 基类 [`WidgetWindowBase : Microsoft.UI.Xaml.Window`](https://github.com/Tianyu199509/DeskBox/blob/b0adc5e4668f7beeb51de2b0c88ae8c3ec97c194/src/DeskBox/Views/WidgetWindowBase.cs#L31)，具体实现在 [`ContentWidgetWindow.xaml.cs`](https://github.com/Tianyu199509/DeskBox/blob/b0adc5e4668f7beeb51de2b0c88ae8c3ec97c194/src/DeskBox/Views/ContentWidgetWindow.xaml.cs#L60-L110)：构造时 `WindowNative.GetWindowHandle` → `Win32Interop.GetWindowIdFromWindow` → `AppWindow.GetFromWindowId`，再调用 `ConfigureWindowCore()`。
- **每个格子 = 一个独立顶层 HWND**（同组格子共享一个 HWND，组内切换内容）；`WidgetManager` 持有窗口集合，全在同进程。
- `ConfigureWindowCore()`（[`WidgetWindowBase.Bounds.cs#L100-L128`](https://github.com/Tianyu199509/DeskBox/blob/b0adc5e4668f7beeb51de2b0c88ae8c3ec97c194/src/DeskBox/Views/WidgetWindowBase.Bounds.cs#L100-L128)）做了这些事：

```csharp
// 1) 无边框、固定尺寸的 Overlapped presenter
WindowShellState.TryApplyBorderlessOverlappedPresenter(AppWindow);
//    presenter.IsResizable / IsMaximizable / IsMinimizable = false;
//    presenter.SetBorderAndTitleBar(false, false);

// 2) 工具窗口：任务栏不显示、不进 Alt+Tab
exStyle |= WS_EX_TOOLWINDOW;
WindowShellState.TryHideFromSwitchers(AppWindow);   // IsShownInSwitchers=false + 清 WS_EX_APPWINDOW

// 3) Win32 兜底剥掉标题栏/边框
style &= ~(WS_CAPTION | WS_BORDER | WS_DLGFRAME | WS_THICKFRAME);
SetWindowPos(hWnd, IntPtr.Zero, 0,0,0,0,
    SWP_NOMOVE|SWP_NOSIZE|SWP_NOZORDER|SWP_NOACTIVATE|SWP_FRAMECHANGED);

ExtendsContentIntoTitleBar = false;
ApplyDwmBorderStyle(...);      // DWM 边框色
ApplyWindowCornerPreference(); // Win11 圆角偏好
DisableWindowFrameShadow(HWnd); // 去掉系统投影
```

要点：
- 面板「无边框」是**双保险**：WinUI 的 `OverlappedPresenter.SetBorderAndTitleBar(false,false)` + 直接改 `GWL_STYLE` 并 `SWP_FRAMECHANGED` 生效（[`WindowShellState.cs#L60-L77`](https://github.com/Tianyu199509/DeskBox/blob/b0adc5e4668f7beeb51de2b0c88ae8c3ec97c194/src/DeskBox/Helpers/WindowShellState.cs#L60-L77)）。
- 「不出现在任务栏 / Alt+Tab」用 `WS_EX_TOOLWINDOW` + 清 `WS_EX_APPWINDOW` + `AppWindow.IsShownInSwitchers=false`，全部包了 try/catch（早期登录会话会返回 `E_NOTIMPL`，**降级而不是崩**）。
- 材质：Mica / Acrylic 走 `DesktopAcrylicController` / `MicaController`，Win10 有降级路径；`app.manifest` 声明 **PerMonitorV2** DPI、`asInvoker`、`longPathAware`、UTF-8。

### 2.2 置顶与层级（这里与 MoneyBook 需求相反，务必注意）

DeskBox 有三档层级模式（`WidgetLayerMode`：`Dynamic` / `DesktopPinned` / `QuickReveal`，见 [`WidgetShellSettingsSlice.cs#L91`](https://github.com/Tianyu199509/DeskBox/blob/b0adc5e4668f7beeb51de2b0c88ae8c3ec97c194/src/DeskBox/Models/WidgetShellSettingsSlice.cs#L91-L111)）：

- **默认 `Dynamic`**：格子平时沉在**桌面层**（不压在前台应用之上），点击/托盘唤起时**临时**抬到最前；`DesktopPinned` 则把窗口彻底「床」到 Explorer 桌面图标宿主（DefView / WorkerW）之下，表现完全像桌面图标。
- **不是常驻 `WS_EX_TOPMOST`**。代码注释明确说这是有意设计（[`WidgetWindowBase.cs#L144-L152`](https://github.com/Tianyu199509/DeskBox/blob/b0adc5e4668f7beeb51de2b0c88ae8c3ec97c194/src/DeskBox/Views/WidgetWindowBase.cs#L144-L152)）：*"this is intentionally logical state rather than the Win32 TOPMOST flag"*。
- 临时抬升的实现演进出过坑：早期用「`HWND_TOPMOST` 脉冲再 `HWND_NOTOPMOST`」，会和 IME 候选窗等常驻置顶窗争抢 topmost 尾部造成闪烁（#375），后来改成对非 topmost 窗口直接 `HWND_TOP`（[`WidgetLayerService.cs#L323-L340`](https://github.com/Tianyu199509/DeskBox/blob/b0adc5e4668f7beeb51de2b0c88ae8c3ec97c194/src/DeskBox/Services/WidgetLayerService.cs#L323-L340)）。
- 抬升后有 **2 秒兜底定时器** `TopMostSafetyTimer`（[`WidgetWindowBase.Interaction.cs#L98-L200`](https://github.com/Tianyu199509/DeskBox/blob/b0adc5e4668f7beeb51de2b0c88ae8c3ec97c194/src/DeskBox/Views/WidgetWindowBase.Interaction.cs#L98-L200)），负责把「该降下去但没降下去」的窗口拉回桌面层，且对拖拽中/弹窗中/动画中会推迟。
- **真正常驻置顶的是「弹窗类」窗口**，这才是 MoneyBook 小窗该看的部分：
  - `QuickCapturePopoutWindow`（便签弹窗）：`OverlappedPresenter.IsAlwaysOnTop = true`，并有 `SetAlwaysOnTop()` 运行时开关（[#L128-L133](https://github.com/Tianyu199509/DeskBox/blob/b0adc5e4668f7beeb51de2b0c88ae8c3ec97c194/src/DeskBox/Views/QuickCapturePopoutWindow.xaml.cs#L128-L133)、[#L234-L246](https://github.com/Tianyu199509/DeskBox/blob/b0adc5e4668f7beeb51de2b0c88ae8c3ec97c194/src/DeskBox/Views/QuickCapturePopoutWindow.xaml.cs#L234-L246)）。
  - `StackPopoverHostWindow`：`WS_EX_TOOLWINDOW | WS_EX_TOPMOST` + 无边框 presenter + 隐藏用 DWM cloak（[#L59-L80](https://github.com/Tianyu199509/DeskBox/blob/b0adc5e4668f7beeb51de2b0c88ae8c3ec97c194/src/DeskBox/Views/StackPopoverHostWindow.cs#L59-L80)）。类注释写了一个很值钱的教训：**用 XAML `Popup` 做浮层会每次开关泄漏原生内存（top-level island 泄漏），改成「一次创建、常驻隐藏」的独立窗口后回到基线**。

### 2.3 拖动、位置记忆、吸附

- 拖动是**自绘指针手势**（`PointerPressed/Moved` 捕获 + `SetWindowPos`/`AppWindow.Move`），不是 `WM_NCHITTEST` + `HTCAPTION`。Win10 上 `AppWindow.Move` 会闪烁/掉帧，所以有 `MoveWindowInteractive` 走 `SetWindowPos(SWP_NOACTIVATE)` 的兼容分支（[`WindowShellState.cs#L325-L350`](https://github.com/Tianyu199509/DeskBox/blob/b0adc5e4668f7beeb51de2b0c88ae8c3ec97c194/src/DeskBox/Helpers/WindowShellState.cs#L325-L350)）。
- 尺寸约束走 `WM_GETMINMAXINFO`，并把最小尺寸**按当前显示器工作区钳制**（高分屏小屏不裁边，[`WindowShellState.cs#L281-L318`](https://github.com/Tianyu199509/DeskBox/blob/b0adc5e4668f7beeb51de2b0c88ae8c3ec97c194/src/DeskBox/Helpers/WindowShellState.cs#L281-L318)）。
- 位置记忆是**按显示器拓扑 + 显示器硬件身份**存的（拔屏/接回/DPI 变化/睡眠后能复原），不是裸坐标。
- **DeskBox 没有「贴屏幕边缘吸附」功能**（全仓无 `SnapToEdge` 之类实现）。MoneyBook 需求里的吸附必须自研——`scripts/probes/probe_pyside6_floating_card.py` 里的纯函数 `snap_values()` 已经是可用起点。

### 2.4 拖放文件（这是它最值得读的部分）

同一份「拖入」实现里有**三条并行通道**，因为 Windows 上不同来源行为不同：

| 通道 | 机制 | 为什么需要 |
| --- | --- | --- |
| XAML 路由事件 | `AllowDrop` + `DragOver/Drop` | WinUI 内部/同进程拖拽最省事 |
| `WM_DROPFILES` | `DragAcceptFiles(hWnd,true)` + 子类化拦截 `WM_DROPFILES` | 微信 / QQ 等老派应用只会发这个 |
| OLE `IDropTarget` | `OleInitialize` + `RegisterDragDrop(hWnd, target)`，自实现 COM 靶（`NativeDropTarget`，3421 行） | 浏览器/压缩软件给的是「虚拟文件」（`CFSTR_FILEDESCRIPTOR`，**没有本地路径**），需要 `IDataObject` 才能拿到 |

关键细节：

- 入口在 [`ContentWidgetWindow.NativeDragDrop.cs#L69-L90`](https://github.com/Tianyu199509/DeskBox/blob/b0adc5e4668f7beeb51de2b0c88ae8c3ec97c194/src/DeskBox/Views/ContentWidgetWindow.NativeDragDrop.cs#L69-L90)：`AllowShellDragDropMessages(HWnd)` + `InstallNativeFileDropBridge()`；子类化目标其实是 WinUI 3 的真实子窗口 `Microsoft.UI.Content.DesktopChildSiteBridge`（用 `WM_PARENTNOTIFY`/`WM_CREATE` 追出来）。
- `AllowShellDragDropMessages` 先 `ChangeWindowMessageFilterEx(WM_DROPFILES / WM_COPYDATA / WM_COPYGLOBALDATA, MSGFLT_ALLOW)` 再 `DragAcceptFiles`（[`Win32Helper.cs#L529-L547`](https://github.com/Tianyu199509/DeskBox/blob/b0adc5e4668f7beeb51de2b0c88ae8c3ec97c194/src/DeskBox/Platform/Win32Helper.cs#L529-L547)）——这是为了**提权场景下不被 UIPI 拦消息**。
- 三条通道必须**去重**：用「手势 epoch + 首次路径」判定同一次拖放只处理一次（代码里 `_inboundGestureEpoch` / `_lastNativeDropFirstPath`）。
- 「往哪放」的语义收敛到**单一策略类** `ItemDropBehaviorPolicy`（文件夹导入 / 堆叠导入 / 用应用打开 / 回收站），三条通道都查它，所以不会出现「拖放行为不一致」。
- 虚拟文件必须**物化**：`DropStagingFileOps` 在 `IDropTarget::Drop` 返回 `S_OK` 前把外部临时目录内容拷到自有 `VirtualDrops` 根（同步上限 512 MB），否则拖放源会立刻删掉暂存目录。
- 拖出方向有一份「目标感知」策略 `TargetAwareDropEffectPolicy`：对桌面/自身给 `MOVE`，对资源管理器**留空**让它走系统「同盘移动/跨盘复制」，对第三方（微信、浏览器）一律 `COPY`，防止误删原件。
- 改 `Copy/Move` 意图靠 `IDropTarget` 里读到的修饰键 + `Preferred DropEffect`（`NativeDropIntentEventArgs` 里保存了 `CopyRequested/ShortcutRequested/RightButtonDrag/KeyState/AllowedEffects`）。

**提权即拖放全废**：`app.manifest` 是 `asInvoker`；`DragDropPermissionService` 把完整性级别不匹配分成 `AppAboveShell`（UIPI 双向拦截 OLE 拖放，可自愈：不提权重启）和 `ShellAboveApp`（托盘都建不出来，不可自愈）两种，并弹窗解释 + 一键以普通权限重启。

### 2.5 多窗口通信

- **格子之间没有 IPC**：全在同一个进程，靠 `WidgetManager.*`（共 21,652 行）用事件/集合协调。
- 只有 **设置窗口** 和 **Widget Studio** 跑在隔离的伴生进程里（为了回收内存），通信是**命名管道 + JSON 行信封**：`SettingsIpcServer`（主进程）/ `SettingsIpcClient`（伴生进程），请求 `id` + `method` 严格配对，支持主进程向伴生进程推事件，断管时 fail-fast（[`SettingsIpcServer.cs`](https://github.com/Tianyu199509/DeskBox/blob/b0adc5e4668f7beeb51de2b0c88ae8c3ec97c194/src/DeskBox/Services/SettingsIpcServer.cs)、[`PipeBoundedLineReader.cs`](https://github.com/Tianyu199509/DeskBox/blob/b0adc5e4668f7beeb51de2b0c88ae8c3ec97c194/src/DeskBox/Services/Ipc/PipeBoundedLineReader.cs)）。
- 管道安全做得很实：ACL 只给当前用户 SID，且加 `S:(ML;;NW;;;ME)` **中完整性强制标签**（低完整性进程无法连），拒绝远程客户端（`SingleInstanceAndActivationInterop.TryCreateMediumIntegrityCurrentUserPipeServer`）。
- 伴生进程生命周期由主进程兜底：先礼貌关闭，超时后 `host.Kill()`（[`App.SettingsHostCoordinator.cs#L1291-L1310`](https://github.com/Tianyu199509/DeskBox/blob/b0adc5e4668f7beeb51de2b0c88ae8c3ec97c194/src/DeskBox/App.SettingsHostCoordinator.cs#L1291-L1310)），没上 Job Object。

### 2.6 随主程序启动、退出

DeskBox 本身就是「主程序」，所以它面对的是「应用怎么起、怎么死」：

| 关注点 | 做法 |
| --- | --- |
| 单实例 | 命名互斥量 `DeskBox_SingleInstance_Mutex_<scope>`（App 构造期就抢占），并有激活事件把参数转给已存在实例 |
| 开机自启 | 优先写**计划任务**（直写 schtasks XML，不 spawn `schtasks.exe`），失败回退 `HKCU\...\Run`，并清理历史「启动文件夹 .lnk」方式；启动目标分 `Current / Companion / Missing / OtherInstallation / Unknown` 多类判定，避免自启指向旧安装 |
| 启动韧性 | 启动看门狗线程（90 秒无进展即判定失败并退出，避免「拿着互斥量却没 UI」）；崩溃后靠 ARSO（`RegisterApplicationRestart`）拉起；正常退出时**注销** ARSO |
| 常驻面 | 托盘 `NativeTrayIconHost`（`Shell_NotifyIcon` + 自绘 `TrackPopupMenuEx`）是唯一长期 UI；关掉所有格子 ≠ 退出 |
| 退出路径 | 只从托盘「退出」/ 更新 / 重启进入 `ShutdownApplicationAsync()`：置标志 → 关格子 → 停服务 → 关托盘与生命线 → 释放互斥量 → 3 秒硬退出兜底线程（防 XAML 循环不退） |

---

## 3. 对照 MoneyBook 现状：能用什么、要改什么

### 3.1 MoneyBook 现状（读代码得到的事实）

| 项 | 现状 | 证据 |
| --- | --- | --- |
| 小窗实现 | `FilePanel` 是 **Flet 页面内的 overlay 容器**，`left/top` 绝对定位，不是 OS 窗口；`show()` 往 `page.overlay` 追加，`hide()` **顺手把 `panel_enabled` 写成 False** | [`filepanel.py#L108-L165`](../filepanel.py#L108-L165) |
| 拖入 | **没有**。只有 `on_hover` 占位，`stage_files()` 没有调用方（README 已列为待办 3） | [`filepanel.py#L78-L85`](../filepanel.py#L78-L85)、[`README.md`](../README.md) §9 |
| 拖动/吸附 | `_snap_edge()` 写好但**没有接拖动回调**（待办 4）；位置存的是相对主窗口的容器坐标 | [`filepanel.py#L149-L180`](../filepanel.py#L149-L180) |
| 业务 | 复制/移动、批量勾选、目标文件夹（tkinter 选目录）、同名 `(1)` 重命名 —— **这部分是对的，应保留** | [`filepanel.py#L257-L292`](../filepanel.py#L257-L292) |
| 启动 | 主窗口起来后按 `settings.panel_enabled()` 加载；顶栏一个按钮开关 | [`main.py#L83-L117`](../main.py#L83-L117) |
| 架构决策 | ADR-011：Flet 0.24.1 无多窗口 → 小窗改 **PySide6 独立进程** `MoneyBookPanels.exe`；`requirements.txt` 已 pin `PySide6-Essentials==6.8.1`；`MoneyBook.spec` 已是双 target，但 `PANELS_SCRIPT` 还指向探针，`panels/host.py` 未落地（M6） | `requirements.txt`、`MoneyBook.spec` §产物、`scripts/probes/probe_pyside6_floating_card.py` |

### 3.2 可以直接借鉴的做法（模式级，不涉及代码拷贝）

1. **浮窗必须是独立顶层窗口，不能用页面内 overlay 假装**。DeskBox 用 XAML `Popup` 做浮层出现过「每次开关泄漏原生内存」，改成「一次创建、常驻隐藏」的独立窗口才回到基线（`StackPopoverHostWindow` 注释）。MoneyBook 的 Flet overlay 同样寄生在主窗口里（离不开主窗口、收不到系统文件拖放、关不掉主窗口的层级），**ADR-011 选独立宿主进程的方向被这份代码从反面印证了**。
2. **无边框 + 任务栏/Alt+Tab 隐身**：`WS_EX_TOOLWINDOW` + 清 `WS_EX_APPWINDOW` + `IsShownInSwitchers=false` + 剥 `WS_CAPTION/WS_BORDER/WS_DLGFRAME/WS_THICKFRAME`。Qt 侧等价物是 `Qt.Tool | Qt.FramelessWindowHint`（探针已覆盖 ①⑦）。
3. **置顶用窗口管理器原生标志，并假设它会掉**。DeskBox 的弹窗（`IsAlwaysOnTop`）与格子（2 秒兜底定时器）都说明：全屏游戏、UAC 安全桌面、Explorer 重启后 topmost 会丢。建议 Qt 侧：`WindowStaysOnTopHint` + 「显示/重新显示时重设一次」+ 用户可暂停。
4. **拖入要假设来源不止资源管理器**。若只做 `dragEnterEvent` 拿 `urls()`，从微信/浏览器/压缩软件拖「虚拟文件」会拿不到本地路径。DeskBox 的解法是 `IDropTarget` + 物化到暂存目录（512 MB 同步阈值）。MoneyBook 可先做「拿不到本地路径就拒绝并提示」，把物化留作后续。
5. **提权 = 拖放废掉**。`asInvoker` 是硬要求；启动时检测「本进程已提权」并提示以普通权限重启（Qt 侧同样适用），比事后排查「为什么拖不进去」便宜得多。
6. **位置记忆别存裸坐标**：存「显示器标识 + 相对工作区的位置」，并在工作区变化/DPI 变化时重算、钳制进 `availableGeometry`（DeskBox 的 `WidgetPositioningService` 思路）。MoneyBook 现在存的是 overlay 相对坐标，换分辨率会跑飞。
7. **伴生进程必须有退出兜底**：主进程退出时先礼貌关闭、超时 `Kill`；更稳的做法是 Windows Job Object（`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`），小窗侧再加心跳超时自杀，避免主程序崩溃留下孤儿窗。
8. **单实例互斥**：DeskBox 用命名互斥量 + 激活事件；MoneyBook 的 ADR-008/M7 计划里的 `CreateMutexW` 同样必要，否则双开会各开一个小窗、抢同一份 settings。

### 3.3 必须改掉 / 不能照搬的地方

| DeskBox 做法 | 为什么不能照搬 |
| --- | --- |
| 「贴桌面层」的 bedding（DefView / WorkerW）+ 动态升降层，约 4,995 行（`WidgetManager.ZOrder` + `WidgetLayerService`） | MoneyBook 需求是**常驻置顶**（[`需求文档.md`](../需求文档.md#L133-L140) §七：*"启动后常驻桌面、置顶"*）。照搬会得到「被前台应用挡住」的行为，直接违反需求 |
| 一个格子 = 一个顶层窗口 + `WidgetManager` 21k 行 | MoneyBook 只有一个小窗，不需要窗口集合/分组/胶囊/协同拖动/跨屏重排 |
| 命名管道 IPC（JSON 信封 + ACL + 中完整性标签） | 小窗与主程序之间只需要「开关 / 位置 / 目标文件夹」这点状态，直接读写共享 KV（SQLite settings）更简单；真正要小心的只是**并发写**（约定 panel 只写 `panel.*` 键） |
| OLE `IDropTarget` + `WM_DROPFILES` + XAML 三通道 + 手势去重 | Qt 的 `dragEnterEvent/dropEvent` 本身就走 OLE，正常场景一条通道够用；三通道是给「微信/浏览器虚拟文件」兜底的，属于二期需求 |
| Rust 原生层、Native AOT、QuickJS、自绘托盘菜单、更新器 | 与 MoneyBook 技术栈无关，全部不引入 |
| 任何源代码片段 | 见 §4.1：GPL-3.0-only，抄了就得整体开源 |

另外两个「顺手要修的现有问题」（与 DeskBox 无关，但读代码时确认了）：

- `FilePanel.hide()` 里 `settings.set_panel_enabled(False)`：**点关闭 = 关掉「启用」开关**，下次启动小窗不再出现，与「单独开关 + 记住开关状态」的语义不一致。
- `_restore_pos()` 用 `page.window.width` 算位置：换成独立宿主窗口后必须改为**屏幕坐标 + 工作区**。

---

## 4. 许可证、依赖、代码量、适配结论

### 4.1 许可证

- DeskBox：**`GPL-3.0-only` + 商业授权**双轨（`LICENSE`、`LICENSING.md`）。GPL 轨道下「分发修改版或把源码集成进软件」必须整体以 GPL-3.0-only 开源并保留版权声明；闭源/OEM/白牌需另行购买商业授权（作者为唯一版权人）。
- MoneyBook：仓库根目录**没有 LICENSE**，只有第三方声明 `THIRD_PARTY_NOTICES` + `LICENSES/`（Qt 的 LGPLv3 合规说明写得很到位）。
- 结论：**在 MoneyBook 明确自身许可证之前，DeskBox 的代码一行都不能拷**（包括大段注释、常量表、枚举命名）。可以借鉴的是「事实性 API 用法」（Win32 常量、调用顺序、`QI` 组合、Qt 标志映射），这类不受版权保护的接口事实不属于表达。

### 4.2 依赖（全部与 MoneyBook 无关，不建议引入任何一项）

| 类别 | 内容 |
| --- | --- |
| SDK | .NET SDK **10.0.404**（`global.json` 锁定）、Visual Studio C++ Build Tools（x64/ARM64） |
| 运行时/库 | Windows App SDK **2.7**、CommunityToolkit.WinUI 8.2、WinUIEx 2.9.3、Markdig 1.6 |
| 原生 | Rust **1.96.0**（`rust-toolchain.toml`）+ 5 个 workspace crate + QuickJS |
| 打包 | Inno Setup 6.5+、MSIX、Authenticode 签名（Certum）+ RFC3161 时间戳 |

MoneyBook 侧对应物已有：`flet==0.24.1`、`cryptography`、`PySide6-Essentials==6.8.1`、PyInstaller（`MoneyBook.spec` 双 target）。**无新增依赖**。

### 4.3 代码量（说明「参考成本」）

| 范围 | 规模 |
| --- | --- |
| C# 合计 | **2506 个文件 / 1,058,218 行** |
| XAML | 64 个文件 / 28,189 行 |
| Rust | 26 个文件 / 23,389 行 |
| 测试 | 891 个文件 / 278,907 行 |
| 「窗口+置顶+拖放」相关子集 | `WidgetWindowBase.*` 13,575 + `ContentWidgetWindow.*` 11,137 + `WidgetManager.ZOrder`+`WidgetLayerService` 4,995 + `NativeDropTarget` 3,421 + `NativeDragDrop` 2,921 + `Win32Helper` 4,278 ≈ **3.4 万行** |
| 仓库体积 | 111 MB（含 57 张截图、117 个 SVG） |

对比 MoneyBook 全仓约 2000 行、小窗需求约 300 行：**这不是「拿一段来用」的关系，而是「读一份 100 万行的工程实现，提炼 8 条经验」的关系。**

### 4.4 适配结论

- **适合借鉴**：窗口样式组合（无边框/工具窗口/隐身/圆角/无阴影）、置顶的「会掉所以要兜」的现实态度、拖放的多来源现实（虚拟文件、UIPI）、位置记忆按显示器而不是坐标、伴生进程的退出兜底。
- **不适合借鉴**：层级模型（桌面层 bedding）、窗口管理框架、IPC 协议、业务模型（它不是中转站）、任何代码与构建链。
- **对 ADR-011 的结论**：**保持**（Flet overlay 方案已证明走不通），并按 §3.2 的 8 条补进 M6 实施清单：
  1. `panels/host.py` 用 `Qt.Tool | FramelessWindowHint | WindowStaysOnTopHint` + `WA_TranslucentBackground`；
  2. 显示/重新显示时重设置顶 + 提供「置顶跟随」开关；
  3. 拖入先支持真实本地路径（资源管理器/桌面），虚拟文件给明确提示；
  4. `asInvoker` 并在检测到提权时提示重启；
  5. 位置存「显示器 + 相对工作区」，吸附用 `snap_values()` 的纯函数并补单元测试；
  6. 主进程退出 → 礼貌关闭 → 超时 `Kill`；小窗心跳自杀；
  7. 主程序补 `CreateMutexW` 单实例（ADR-008）；
  8. 修 `hide()` 把「启用开关」关掉的语义问题，以及屏幕坐标系问题。

### 4.5 风险与回退

| 风险 | 触发条件 | 回退/缓解 |
| --- | --- | --- |
| 双 GUI 栈体积超预算 | 主 ≤120 MB + 宿主 ≤120 MB 目标（`MoneyBook.spec` 注释） | 裁剪 Qt 插件（spec 已排除 WebEngine/Qml/Quick/Multimedia）；超限则考虑小窗直接并入主进程（需先验证 Flet 能否承载第二窗口——探针 1 已证伪，故这条回退等于「降级为 overlay」） |
| PySide6 真机判据不过（③ 置顶、④ 跟手拖动等需目视项） | Windows 真机验收 | 退回 Flet overlay：功能降级为「主窗口内浮层」，拖入靠 `tkinter`/剪贴板，需求需同步改（要写进 ADR，不要悄悄降级） |
| 置顶误伤全屏游戏/演示 | 用户全屏 | 提供「置顶暂停」开关 + 启动时检测全屏应用 |
| 提权导致拖放不可用 | 用户以管理员运行 | 检测 + 提示重启（DeskBox 的 `DragDropPermissionService` 分类可照抄「思路」） |
| 主进程崩溃留下孤儿小窗 | 异常退出 | Job Object `KILL_ON_JOB_CLOSE` + 小窗心跳超时退出 |
| 两进程并发写 settings | 主程序与小窗同时写 | 键空间隔离（`panel.*`）+ 事务重试；或 panel 只发意图、由主程序落库 |

---

## 5. 参考索引（想深挖时按这个顺序读）

| 主题 | 文件 | 行数 |
| --- | --- | --- |
| 窗口初始化总入口 | `src/DeskBox/Views/WidgetWindowBase.Bounds.cs` `ConfigureWindowCore()` L100-L195 | 1,844 |
| 无边框/隐身/置顶 presenter | `src/DeskBox/Helpers/WindowShellState.cs` L27-L129、L281-L380 | 381 |
| 临时置顶 + 2 秒兜底 | `src/DeskBox/Views/WidgetWindowBase.Interaction.cs` L98-L200 | 1,136 |
| 层级/桌面层 bedding | `src/DeskBox/Services/WidgetLayerService.cs`、`WidgetManager.ZOrder.cs` | 2,314 + 2,681 |
| 常驻置顶弹窗范例 | `src/DeskBox/Views/StackPopoverHostWindow.cs`、`QuickCapturePopoutWindow.xaml.cs` L128-L246 | — |
| OLE 拖放靶 | `src/DeskBox/Helpers/NativeDropTarget.cs` | 3,421 |
| 三通道拖入接线 | `src/DeskBox/Views/ContentWidgetWindow.NativeDragDrop.cs` | 2,921 |
| 拖放语义/物化/去重 | `Services/ItemDropBehaviorPolicy.cs`、`Platform/DropStagingFileOps.cs`、`Services/DragDrop/*` | 1,589（目录） |
| 提权与拖放诊断 | `src/DeskBox/Services/DragDropPermissionService.cs` | — |
| IPC 管道 | `Services/SettingsIpcServer.cs`、`SettingsIpcClient.cs`、`Services/Ipc/PipeBoundedLineReader.cs` | 536 + 302 + — |
| 自启/单实例/退出 | `Services/DirectStartupService*.cs`、`Platform/SingleInstanceAndActivationInterop.cs`、`App.xaml.cs` L7099+ | — |
| 用户向的拖放说明（中文） | `docs/articles/05-global-wake-and-drag-drop.md` | — |

---

*本简报只做只读分析，未修改 DeskBox 与 MoneyBook 任何代码。*
