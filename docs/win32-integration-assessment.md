# Windows 专属能力评估：磁力访问窗（A）／瞬态浮窗（B）

> 状态：**评估中，待裁决**（本文不含任何代码改动）
> 定位：需求 v1.1 之外的两项**新增能力提案**（拟入需求 v1.2），不是既有功能的缺陷修复
> 日期：2026-12-28
> 关联基线：`需求文档.md` v1.1 §七、`docs/M0-probes.md`（ADR-011）、架构 v1.1 风险 R26–R32
> 证据等级沿用 M0 约定：`PASS` = 已在本仓库/环境验证；`MS-DOC` = 微软文档或既定平台行为；`WIN-TBD` = 需 Windows 真机确认。

---

## 0. 结论摘要

| 能力 | 可行性 | 推荐落地形态 | 需要提权 | 新依赖 | 与「数据全部本地、不联网」冲突 |
|---|---|---|---|---|---|
| **A 磁力访问窗** | **部分可行**：标准「打开/保存」对话框可识别、可填路径；自绘对话框（Office 后台、WPS、7-Zip 等）不可识别 | 先「拖出」→ 再「前台触发 + 填路径」→ 最后「常驻监听自动弹条」 | 否 | 阶段 0/1 为 0，UIA 阶段可选 1 个 | 否 |
| **B 瞬态浮窗** | **可行**（高完整性目标例外） | 全局热键 + 不抢焦点浮窗 + 剪贴板粘贴，UIA 作增强 | 否 | 0 | 否 |

五条关键判断：

1. **所有 Win32/UIA 代码必须落在 PySide6 宿主进程**（ADR-011 的 `panels/host.py`），不能放 Flet 进程：Flet 0.24.1 桌面态 Python 侧无主窗口 HWND、无自建消息泵、无第二原生窗口 API（M0 探针 1 已证伪，`PASS`）。因此两项能力的前置条件是 **M6 宿主落地 + 一条最小 IPC**，不是"加个按钮"。
2. **「直接选中文件」在别人的对话框里没有跨进程 API**。能可靠做到的是「填入完整路径 + 确认（等价于用户点打开/保存）」；真正的"在列表里选中"要么依赖 UIA 虚拟化项（脆弱），要么需要拿到对方的 `IFileDialog`/`IShellBrowser` 指针（跨进程 COM 不暴露，只能靠注入 → 明确否决）。"在资源管理器里选中"用我们自己的进程调 `SHOpenFolderAndSelectItems` 即可，不涉及对方窗口。
3. **覆盖率不可能 100%**。同一句"打开/保存"背后至少四套实现：经典 `GetOpenFileName`、现代 `IFileDialog`、UWP/WinUI 选择器（常在 `PickerHost.exe` 独立进程）、应用自绘对话框。第一类可用窗口消息，第二/三类必须 UIA，第四类无解。**先做兼容矩阵，再决定投入比例。**
4. **不做任何注入式方案**：不 `SetWindowsHookEx` 注入 DLL、不 `WH_KEYBOARD_LL`、不远程线程、不远程 COM。只用 `SetWinEventHook(WINEVENT_OUTOFCONTEXT)` + `RegisterHotKey` + UIA + `SendInput`，全部用户态、免提权、进程退出即自动清理，也是杀软误报最小的一组。
5. **需求文档 §七「不做跟随 Windows 资源管理器的进程 hook」与能力 A 字面冲突**，需要改写成「不做注入式 hook；允许 out-of-context 事件钩子」，否则不能在基线内实现。这条应作为需求 v1.2 的显式变更项，由产品侧拍板（见 §10 Q1）。

---

## 1. 现状与前置事实（决定方案边界）

| # | 事实 | 证据 |
|---|---|---|
| 1 | 当前"悬浮小窗"是 **Flet overlay 容器**，挂在主窗口 `page.overlay` 上，不是独立原生窗口 | [filepanel.py](../filepanel.py) `show()` 中 `page.overlay.append(self.container)` |
| 2 | Flet 0.24.1 **没有**创建第二个原生窗口的 API，`Window` 是 `Page` 的属性代理 | `docs/M0-probes.md` §2（`PASS`） |
| 3 | 因此小窗改为 PySide6 独立进程宿主（ADR-011），`panels/host.py` **尚未落地**（M6 任务） | `MoneyBook.spec` 中 `PANELS_SCRIPT` 仍指向探针脚本 |
| 4 | Flet 桌面态 Python 侧与 Flutter 客户端是两个进程，窗口操作是 RPC；Python 侧拿不到 HWND，也没有可供 `SetWinEventHook` 回调的消息循环 | `main.py` 仅用 `ft.app(target=main)`；`MS-DOC`/`WIN-TBD` |
| 5 | 主程序与宿主之间**目前没有任何 IPC**；宿主还没有"小窗模型"（暂存列表、目标目录）可共享 | 仓库无 `panels/` 目录、无 IPC 模块 |
| 6 | 无托盘图标、无跨进程单实例互斥（`CreateMutexW` 属 ADR-008/M7，未实现） | `README.md` §7.4、§9 |
| 7 | 密码复制走 `page.set_clipboard` 裸写，未做「排除剪贴板历史/云同步」标记 | [secrets.py](../pages/secrets.py) `_copy()` |

**推论**：能力 A/B 的技术难点不在 Win32 调用本身，而在"**谁有窗口、谁有消息循环、谁持有中转站数据**"这三件事目前分属两个（即将三个）实体。所以本文把「进程与模块边界」放在方案之前（§5）。

---

## 2. 能力 A：磁力访问窗

### 2.1 目标拆解（四个子问题，难度差一个数量级）

| 子问题 | 内容 | 难度 | 结论 |
|---|---|---|---|
| A-a | 识别"前台出现了文件对话框，且是打开还是保存" | 中 | 可靠度取决于对话框实现类型 |
| A-b | 把小条吸附到对话框旁（移动、多屏、混合 DPI 跟随） | 低 | 纯几何，可完全离线验证 |
| A-c | 把中转站里的文件/目录路径填进对话框并确认 | 中 | 两代对话框两套打法 |
| A-d | 在对话框文件列表里"选中"但不关闭对话框 | 高 / 无通用解 | 不做（见 §0 判断 2） |

**产品语义建议**：把 A-c 定义为「填入并确认」，与用户手动点"打开/保存"等价；把 A-d 降级为「打开所在文件夹并选中」（`explorer /select,` 或 `SHOpenFolderAndSelectItems`，本进程 shell API，100% 可控），二者在 UI 上分别叫「填入」和「定位」。

### 2.2 路径对比

| 编号 | 路径 | 原理 | 覆盖 | 权限/UIPI | 主要失败模式 | 代码面 | 推荐 |
|---|---|---|---|---|---|---|---|
| **A0** | **拖出**（`QDrag` + `text/uri-list` → `CF_HDROP`） | 用户从中转窗把条目拖到目标对话框，由系统 OLE 拖放完成填充 | 所有接受文件拖放的目标：标准对话框、浏览器上传区、Office 插入、微信/QQ 发送区 | 无 | 需要用户按住鼠标；置顶小窗会挡住落点（需拖动开始时自动淡出/让位） | 小（Qt 原生能力） | **首选，阶段 0** |
| **A1** | 经典对话框消息填充 | `#32770` + `ComboBoxEx32 > ComboBox > Edit`：`WM_SETTEXT` 写路径，`BM_CLICK` 点 `IDOK` | 仅 `GetOpenFileName`/`GetSaveFileName`（comdlg32）派生的老式对话框 | 同/低完整性可；高完整性被 UIPI 静默拦截 | 现代对话框无真实 `Edit` 子窗口 → 无效；目标线程忙时 `SendMessage` 可能挂起（须 `SendMessageTimeout` + `SMTO_ABORTIFHUNG`） | 中 | 阶段 2 |
| **A2** | UIA 填值 | `CUIAutomation` 找到文件名 `Edit` → `ValuePattern.SetValue(path)` → 找到"打开/保存" `Button` → `InvokePattern.Invoke()` | 现代 `IFileDialog`（Explorer/Chrome/Edge/Electron/Firefox/VS/Office 插入文件）、多数 UWP/WinUI 选择器 | 同上；**UIA 客户端建议跑在 MTA 线程** | 本地化文案不可用于定位；自动化 ID 随版本变化；目标卡死会让 UIA 调用长时间阻塞；部分自绘控件不实现 `ValuePattern` | 大（含 COM/打包/线程） | 阶段 3 |
| **A3** | 剪贴板 + `SendInput` | 复制路径 → 聚焦对话框 → `Ctrl+V` → `Enter` | 几乎所有能接受键盘输入的对话框（含自绘）；对 A1/A2 是通用兜底 | `SendInput` 受 UIPI 限制，高完整性前台窗口静默失败 | 覆盖用户剪贴板；输入法/焦点竞态；对话框在"选择文件夹"模式时行为不同 | 小 | **兜底常备** |
| **A4** | 常驻 `SetWinEventHook` 自动弹条 | `EVENT_OBJECT_SHOW` + `EVENT_SYSTEM_FOREGROUND` 过滤 `#32770`，自动计算位置并显示小条 | 只解决 A-a/A-b，不解决 A-c | 免提权；out-of-context 钩子收不到高完整性进程事件 | 事件洪泛（须节流）、全量监听带来的隐私与杀软观感 | 中 | 阶段 3 可选项 |
| **A5** | Shell 扩展（右键"发送到中转站"/上下文菜单） | 注册 `SendTo` 快捷方式或 shell 扩展 | 把文件送进中转站，不解决"填进对话框" | 无 | 不满足核心诉求，只作补充 | 小 | 可选补充 |
| **A6** | 注入/远程 COM 取 `IFileDialog` | 注入对端进程直接调 COM | 理论全覆盖 | 需 `SetWindowsHookEx`/远程线程 | 杀软必然拦截、签名与合规成本高、崩溃可波及宿主应用 | 大 | **否决** |

**结论**：A 的可行部分是"识别 + 定位 + 填入并确认"，推荐用 **A0 →（A2 | A1）→ A3** 的降级金字塔，**A4 只作为体验优化**（自动弹条），失败一律静默降级、不弹错误。

### 2.3 两代对话框的实现差异（工程关键）

| 类型 | 顶层类名 | 内部结构 | 可用打法 | 典型应用 |
|---|---|---|---|---|
| 经典通用对话框 | `#32770` | `ComboBoxEx32 > ComboBox > Edit` + `IDOK` 按钮 | A1（消息）/ A2 / A3 | 老式 MFC/Win32 程序、部分国产工具 |
| 通用项目对话框 `IFileDialog`（Vista+） | `#32770` | `DirectUIHWND`（DirectUI 自绘，**无真实 Edit 子窗口**） | A2 / A3，A1 **无效** | Explorer、Chrome/Edge、Electron 系、Firefox、VS Code、Office「插入图片/对象」 |
| UWP/WinUI 选择器 | 常在 `PickerHost.exe` 独立进程 + XAML 树 | 控件树与 ID 均不同 | A2 / A3 | 照片、邮件、WinUI3 应用、Win11 记事本 |
| 应用自绘对话框 | 各自类名（非 `#32770`） | 不可枚举语义 | 仅 A0 / A3（人工确认） | Office 后台「打开/另存为」、WPS、7-Zip、部分国产 IM 面板 |

由此得出两条硬约束：

- **不能用本地化标题/控件名做判定**（"打开/Open""文件名:/File name:"）。定位顺序应为：控件类名与控件 ID（经典）→ `ControlType` + 结构关系（现代）→ 焦点 + `Ctrl+A`/`Ctrl+V`/`Enter`（通用）。
- **A1 与 A2 必须先判类型再动手**：先枚举子窗口，存在 `DirectUIHWND` 就走 A2，存在 `Edit` 就走 A1，两者都不满足直接 A3。

### 2.4 吸附条本身（这部分可以离线做完）

| 事项 | 做法 | 坑 |
|---|---|---|
| 窗口样式 | `Qt::Tool` + `WindowStaysOnTopHint` + `WA_ShowWithoutActivating` + `WindowDoesNotAcceptFocus`（对应 `WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE`） | 不抢焦点是硬要求：点击小条不能让对话框失去焦点 |
| 对话框矩形 | `DwmGetWindowAttribute(DWMWA_EXTENDED_FRAME_BOUNDS)` | `GetWindowRect` 在 Win10/11 含 7–8 px 不可见边框，直接用会偏移 |
| 屏幕钳制 | `MonitorFromWindow` + `GetMonitorInfo` 工作区 | 不能按主屏算，多屏/任务栏位置都会错 |
| DPI | 宿主为 Per-Monitor v2（Qt6 默认）；`EXTENDED_FRAME_BOUNDS` 是物理像素，Qt 几何是逻辑像素 | 跨不同缩放率的屏时须按**目标屏** `devicePixelRatio` 换算，否则小条错位 |
| 跟随 | `EVENT_OBJECT_LOCATIONCHANGE` 节流 ≥100 ms；`EVENT_SYSTEM_FOREGROUND` 切走即隐藏；`EVENT_OBJECT_HIDE/DESTROY` 销毁 | 事件回调里只做入队，禁止回调内直接调 UIA/读磁盘 |
| 键盘可达性 | 无焦点窗键盘不可达 | 必须同时提供热键入口（与能力 B 共用热键框架） |

### 2.5 覆盖矩阵（待真机填写，作为阶段 2/3 的验收表）

| 目标应用 | 对话框类型（预期） | A0 拖出 | A2 UIA 填值 | A1 消息填充 | A3 粘贴 | 备注 |
|---|---|---|---|---|---|---|
| 资源管理器 打开/另存为 | IFileDialog | 待测 | 待测 | 无效 | 待测 | 基线场景 |
| Chrome / Edge 上传、下载另存 | IFileDialog | 待测 | 待测 | 无效 | 待测 | 学生高频 |
| Firefox | IFileDialog | 待测 | 待测 | 无效 | 待测 | |
| VS Code / 其它 Electron | IFileDialog | 待测 | 待测 | 无效 | 待测 | |
| Office「插入图片/对象」 | IFileDialog | 待测 | 待测 | 无效 | 待测 | |
| Office「打开/另存为」后台 | 自绘（非对话框） | — | 不可识别 | 不可识别 | 仅手动粘贴 | 预期不支持 |
| 微信 / QQ 发送文件面板 | 待测（混合） | 待测 | 待测 | 待测 | 待测 | 需真机定性 |
| WPS | 自绘 + 部分系统对话框 | 待测 | 部分 | 部分 | 待测 | |
| 7-Zip | 自绘 | — | 不可识别 | 不可识别 | 仅手动粘贴 | |
| Win11 记事本 / 照片 | WinUI 选择器（可能独立进程） | 待测 | 待测 | 无效 | 待测 | 控件树不同 |
| 以管理员运行的程序 | 任意 | UIPI 拦截 | UIPI 拦截 | UIPI 拦截 | 静默失败 | 预期不支持，需提示 |

> 建议的真机取证工具：Accessibility Insights for Windows / Inspect.exe / Spy++，中英系统各录一份控件树（见 §11）。

---

## 3. 能力 B：瞬态浮窗

### 3.1 全局热键

| 方案 | 权限 | 风险 | 取舍 |
|---|---|---|---|
| **`RegisterHotKey`（推荐）** | 免提权，用户态 | 组合被占用返回 `ERROR_HOTKEY_ALREADY_REGISTERED (1409)`；`Win+*` 多数被系统保留 | 拿到 `WM_HOTKEY` 后自己决定弹窗；冲突时引导改键 |
| `WH_KEYBOARD_LL` 低级键盘钩子 | 免提权 | 行为特征等同键盘记录器，杀软/EDR 高危；需常驻钩子；拖慢全系统输入 | **否决** |
| Raw Input / 轮询 `GetAsyncKeyState` | 免提权 | 漏键、功耗、无组合语义 | 否决 |

实现要点：宿主 `QApplication` 自带消息泵，用 `QAbstractNativeEventFilter` 接 `WM_HOTKEY` 即可；热键随能力开关**按需注册/注销**，不常驻；主程序退出 → 宿主退出 → 系统自动回收热键与钩子（out-of-context 钩子随安装线程结束自动移除，`MS-DOC`）。

### 3.2 粘贴到前台输入框：四条路径

| 路径 | 覆盖 | 副作用 | 适用 |
|---|---|---|---|
| **剪贴板 + `SendInput(Ctrl+V)`（推荐主路径）** | 最广，含浏览器地址栏、Office、微信、终端外的大多数输入框 | 覆盖用户剪贴板；注入受 UIPI 限制；部分终端用 `Ctrl+Shift+V` | 默认路径 |
| UIA `ValuePattern.SetValue` | 标准 Win32/UWP/WPF 编辑框；Chromium/Office 富文本可能不实现 | **完全不碰剪贴板**，可先读后写做校验 | 优先尝试，失败降级 |
| `EM_REPLACESEL` / `WM_SETTEXT` | 仅真 `Edit`/`RichEdit` 控件 | 只能定点到具体子窗口 | 特殊场景 |
| `SendInput` 逐字符（`KEYEVENTF_UNICODE`） | 广 | 长文本慢；输入法状态、热键拦截影响；不能输入换行语义 | 剪贴板不可用时 |

主路径顺序建议：**UIA 尝试 → 剪贴板 + `Ctrl+V` → 只复制并提示"请按 Ctrl+V"**（最后一级永不失败，保证可用性）。

三条防错硬约束：

1. **注入前比对前台窗口**：触发时记录 `GetForegroundWindow()`，注入前再取一次，不一致立即中止（防粘到错误窗口）。
2. **绝不主动抢焦点**：浮窗 `NOACTIVATE`，`ShowWindow` 不激活；只有兜底粘贴分支才短暂恢复前台，且用 `GetForegroundWindow` 校验。
3. **不做"用完还原剪贴板"**：还原会与用户操作竞态，且 Win10/11 剪贴板历史已经记录，还原无意义。改为"敏感内容写入时打排除标记"（见 §6）。

### 3.3 浮窗定位

- 跨进程**取不到插入符位置**（`GetCaretPos` 只对调用线程自己的窗口有效）。取对端光标框只能靠 UIA `TextPattern`，慢且不稳。
- MVP 定位策略：**光标所在屏的工作区角**（或光标附近偏移），跟随热键时的鼠标位置；UIA 光标框作为阶段 3 增强。
- 多屏/DPI 与 §2.4 相同（`MonitorFromPoint` + 工作区钳制 + 目标屏 DPR）。

### 3.4 剪贴板盒

- **MVP 仅内存**（环形缓冲，默认 20 条，进程退出即清空）。落盘会引入"AES 加密 + 自动锁定 + 敏感数据入库"的新风险面，应另立 ADR，默认不启用。
- 写入时打三个"排除"格式，避免进入 Windows 剪贴板历史与云同步：
  `ExcludeClipboardContentFromMonitorProcessing`、`CanIncludeInClipboardHistory=0`、`CanUploadToCloudClipboard=0`。
- 该标记应**同时修到密码本复制路径**（当前 `secrets.py::_copy` 是裸写），否则"密码进云剪贴板"是既有隐患，与本能力无关但同批修复更划算。

---

## 4. 权限、UIPI 与会话边界

| 操作 | 同/低完整性目标（普通程序） | 高完整性目标（"以管理员身份运行"） | UAC/锁屏安全桌面 | 其它登录会话 |
|---|---|---|---|---|
| `SetWinEventHook(OUTOFCONTEXT)` | 可收到事件 | **收不到**（UIPI） | 不可达 | 不可达 |
| UI Automation | 可用 | **被拒**（`UIA_E_ELEMENTNOTAVAILABLE`/访问拒绝） | 不可达 | 不可达 |
| `SendMessage/PostMessage` | 可用 | **静默失败**（UIPI，返回值不可靠） | 不可达 | 不可达 |
| `SendInput` | 可用 | **静默失败**（UIPI） | 不可达 | 不可达 |
| `RegisterHotKey` | 本会话可用 | — | 不触发 | 每会话独立 |
| 剪贴板读写 | 可用 | 可用（同会话） | 不可达 | 不可达 |

结论：

- **不需要提权**，也**不应该**提权：提权只能"向下"控制、换来 UAC 弹窗与更差的安全姿态；安装包/清单**不要** `requireAdministrator`（否则整个应用变高完整性，反而破坏"普通用户单机"的定位）。
- 对高完整性目标必须**优雅降级并明确提示**："该窗口以管理员身份运行，无法自动填入"。这是能力边界，不应当作 bug 修。
- 若未来需要覆盖管理员程序，唯一合规路径是"用户手动提权 MoneyBook"，不建议纳入默认方案。

---

## 5. 与现有进程/模块的边界

### 5.1 目标结构

```
┌─────────────────────────────┐        ┌──────────────────────────────────────────┐
│ MoneyBook.exe（Flet 主进程）│        │ MoneyBookPanels.exe（PySide6 宿主，子进程）│
│  main.py / pages/ / db.py   │◀──IPC─▶│  panels/host.py                          │
│  crypto.py / settings.py    │  命名  │   ├ panels/model.py   小窗模型（暂存/目标）│
│  services/backup.py         │  管道  │   ├ panels/panel.py   悬浮中转窗           │
│  ← 唯一 DB 写者             │  或    │   ├ panels/magnet.py  吸附条（NOACTIVATE） │
│                             │  状态  │   ├ panels/hotkey.py  RegisterHotKey      │
│                             │  文件  │   ├ panels/watcher.py SetWinEventHook      │
│                             │        │   └ panels/win32/*    uia / inject / dpi   │
└─────────────────────────────┘        └──────────────────────────────────────────┘
                                          ▲ 只调用本机 API，不联网、不碰数据库
```

### 5.2 五条边界规则

1. **数据层单写者不变**：宿主**不得** `import db` / `crypto`，**不得**打开 `moneybook.db`。否则第二进程会引入 WAL/锁/备份互斥（`services/backup.py` 的 `DATA_LOCK` 是进程内锁，跨进程无效）与迁移竞态，收益远小于代价。
2. **宿主只持有"小窗模型"**：暂存文件列表、目标目录、剪贴板盒（内存）。这些在 M6 本就要搬进宿主，吸附条直接读同一模型，**不需要为新能力再加一层 IPC**。
3. **IPC 最小契约**（Flet ↔ 宿主，建议命名管道 `\\.\pipe\MoneyBookPanels.<sid>`，Qt 侧 `QLocalServer::UserAccessOption` 限制到当前用户；无 Qt 的 Flet 侧用标准库 `multiprocessing.connection` 的 `AF_PIPE` 即可，不引入依赖）：

   | 消息 | 方向 | 载荷 |
   |---|---|---|
   | `hello` | 双向 | `{protocol: 1, pid, version}` |
   | `state` | 宿主 → 主 | `{staged:[{path,size}], targets:[...], panel_visible}` |
   | `panel.toggle` | 主 → 宿主 | `{visible: bool}` |
   | `panel.stage.add` | 主 → 宿主 | `{paths:[...]}` |
   | `feature.set` | 主 → 宿主 | `{magnet: bool, hotkey: bool, hotkey_combo: str}` |
   | `ack` / `error` | 双向 | `{id, code, msg}` |

   版本号 + 未知消息忽略；单条消息上限（如 64 KB）；连接断开即视为宿主重启信号。
   **MVP 可退化为"状态文件 + 原子替换"**（`%LOCALAPPDATA%\MoneyBook\panel_state.json`，写临时文件再 `os.replace`，宿主用 `QFileSystemWatcher` 监听），代码量更小、无管道 ACL 问题，后续再升级为管道。
4. **失败隔离**：宿主崩溃只丢小窗与热键，主程序与数据不受影响；宿主异常退出时由主程序负责重启并重新下发 `feature.set`（避免"热键消失"这类静默失效）。
5. **依赖方向**：`panels/*` 只依赖 `panels/win32/*` 与标准库/Qt；**禁止** `panels → pages|db|services`；`main.py` 通过 IPC 客户端依赖宿主，不直接 import `panels`。

### 5.3 生命周期与单实例

- 需求 v1.1 §七要求"小窗跟随主应用、不单独常驻/自启"——宿主是主程序子进程，满足该约束；但**宿主应在主程序运行期间始终存在**（即使小窗隐藏），否则"小窗关闭 = 热键失效"。即：`panel_enabled` 只控制窗口可见性，不控制宿主进程存活。
- 能力 A/B 使 ADR-008（`CreateMutexW` 跨进程单实例）从"可选"变为**必须**：双开会导致重复热键注册失败、重复吸附条、双份事件钩子。
- 主窗口关闭 = 主程序退出 = 宿主退出 = 钩子/热键全部释放。这条要写进用户文档，避免"关掉后热键失灵"被当作 bug。

---

## 6. 本地性与合规判断

**结论：不冲突。** 两项能力使用的全部是本机操作系统 API（窗口枚举、事件钩子、UIA、剪贴板、`SendInput`），不产生任何外发流量；新增 IPC 用命名管道/状态文件而非 TCP，`README.md` 末尾"不联网、不上传"的表述继续成立（Flet 桌面态本身的回环通信是既有事实，不算新增暴露面）。

但有三个**必须处理**的附带风险：

| 风险 | 说明 | 处理 |
|---|---|---|
| 剪贴板云同步 | Win10/11 剪贴板历史与"跨设备同步"若被用户开启，我们写进剪贴板的路径/文本可能被系统上传到微软云 | 写入时打排除格式（§3.4）；README 增补说明；顺带修 `secrets.py` |
| 读取他人应用数据 | 事件钩子会看到窗口标题/类名，UIA 会读控件树；虽不读正文，仍属"接触其他应用信息" | 默认关闭 + 首次开启时的明确告知；日志只记录"类型/失败码"，**绝不记录路径、窗口标题、文本内容** |
| 组织策略 | 学校/企业设备可能通过组策略/EDR 禁用全局钩子与自动化 | 开启失败时给出可读原因并自动回退到"仅拖出/仅复制"模式 |

---

## 7. 依赖与打包

| 阶段 | 新增依赖 | 打包影响 | 说明 |
|---|---|---|---|
| 阶段 0（拖出）/ 阶段 1（热键+浮窗+粘贴） | **0** | 仅 `PANELS_SCRIPT` 指向 `panels/host.py`，`hiddenimports` 增补 | Win32 全部走 `ctypes`（`user32/ole32/shell32/dwmapi`）；拖放用 Qt 自带 OLE 集成 |
| 阶段 3（UIA） | `comtypes`（约 1 MB） | 需处理运行时生成缓存（`comtypes.client.gen_dir` 指到 `%LOCALAPPDATA%\MoneyBook\comtypes_cache`）+ PyInstaller `hiddenimports` | 这是主要打包风险；不建议用 `pywin32`（体积更大、钩子更多）；`uiautomation` 封装省事但线程/超时不可控，且同样拖 `comtypes` |

其它打包/发布要点：

- **体积**：新增 Python 代码 < 100 KB，Qt 已在宿主内，阶段 0/1 对 240 MB 预算几乎无影响。
- **杀软/SmartScreen**：UIA + `SendInput` + 事件钩子 + 未签名 onedir 包，是误报高发组合。建议在 M7 前完成代码签名；若签不了，则这两个能力**默认关闭**并写进发布说明。
- **单文件 vs 目录**：与 R02 一致继续 onedir，不因新能力改回 `-F`。
- **不新增网络组件**：不要为了 IPC 引入 HTTP/WebSocket 客户端。

---

## 8. 最小可交付（分阶段，每阶段独立可上线、可回退）

### 阶段 0 — 拖出 + 复制路径（0 权限、0 新依赖、0 数据库变更）

- 改动面：`panels/panel.py`（拖出）、`panels/model.py`（条目暴露 `path`）、一个设置项。
- 行为：从中转窗把条目拖到任意"打开/保存"对话框、浏览器上传区、Office、微信发送区；拖动开始时小窗自动淡出/让位，避免挡住落点；失败时提供"复制路径"按钮。
- 验收：资源管理器/Chrome/Word/微信 四个目标可拖入；小窗不因拖动失去置顶或崩溃；`NOACTIVATE` 下拖放正常。

### 阶段 1 — 能力 B（热键 + 瞬态浮窗 + 粘贴）

- 改动面：`panels/hotkey.py`、`panels/transient.py`、`panels/win32/inject.py`、IPC 的 `feature.set`。
- 行为：热键（默认 `Ctrl+Alt+Space`，可改）唤起浮窗；浮窗显示剪贴板盒与中转条目；点击 → 复制 → 粘贴到原前台输入框；粘贴前校验前台未变化。
- 验收：记事本/Chrome 地址栏/Word/微信输入框各 10 次成功率 ≥ 9；浮窗出现时目标输入框**不失焦**；热键被占用时给出可读提示且不崩；关闭开关后 `RegisterHotKey` 被注销（可用 Spy++ 验证无 `WM_HOTKEY`）。
- 回退：设置项关闭即完全停用；删除文件夹即回到 M6 状态。

### 阶段 2 — 能力 A 基础（识别 + 定位 + 经典填充 + 兜底）

- 改动面：`panels/watcher.py`（前台触发式，非常驻）、`panels/magnet.py`、`panels/win32/dialog_fill.py`。
- 行为：热键或"磁吸"按钮触发时，读取当前前台窗口，若是 `#32770` 则计算矩形并显示小条；点击「填入」→ 经典消息路径 → 失败降级剪贴板+`Ctrl+V`+`Enter` → 再失败只复制并提示。
- 验收：经典对话框填入成功；非对话框场景小条不出现；多屏 150% 混合 DPI 下小条位置误差 ≤ 2 px；对话框被移动/关闭后小条跟随或消失；高完整性目标给出明确提示而非静默失败。

### 阶段 3 — 能力 A 现代 + 常驻监听（按需投入）

- 改动面：`panels/win32/uia.py`（MTA 线程 + 取消/超时）、`watcher.py` 升级为常驻 `SetWinEventHook`。
- 行为：`DirectUIHWND` 走 UIA；自动弹条；兼容矩阵回归。
- 验收：§2.5 矩阵中标注"待测"的行全部有结论；UIA 卡死场景（目标进程挂起）不冻结宿主 GUI（用挂起进程注入验证）；失败率统计写入本地诊断日志（不含内容）。

> **建议排期顺序**：阶段 0/1 先行（风险低、不触碰权限模型、可直接受益），阶段 2 视 M6 完成情况插入，阶段 3 在兼容矩阵数据齐备后决定是否投入。**不建议**先做 UIA：它把"依赖 + 线程 + 打包 + 兼容"四类风险一次性引入，却只覆盖阶段 2 的一部分场景。

---

## 9. 风险与回退（R33–R40，延续架构 v1.1 的 R26–R32）

| 编号 | 风险 | 触发条件 | 影响 | 缓解 | 回退 |
|---|---|---|---|---|---|
| R33 | 杀软/EDR 误报 | UIA + `SendInput` + 事件钩子 + 未签名包 | 用户无法安装/运行；口碑受损 | 不用低级键盘钩子与注入；按需注册；代码签名；发布前多引擎扫描 | 关闭能力（默认关）或出"无自动化"构建 |
| R34 | 跨进程 UIA 卡死 | 目标应用无响应/自绘控件实现畸形 | 宿主 GUI 冻结、小条卡住 | UIA 只跑在专用 MTA 线程；`CoEnableCallCancellation`；操作级超时与熔断；UI 线程永不直连 UIA | 熔断后本会话禁用 UIA，降级到剪贴板路径 |
| R35 | 注入到错误窗口 | 用户热键后立刻切窗；时序竞态 | 内容粘到错误位置（最严重的体验事故） | 注入前比对 `GetForegroundWindow`；记录目标 PID/线程；不一致即中止；浮窗全程 `NOACTIVATE` | 中止本次操作并提示"目标窗口已变化" |
| R36 | 剪贴板覆盖/云同步泄露 | 用户剪贴板有重要内容；系统开了剪贴板历史/同步 | 用户数据丢失或上云 | 优先 UIA 路径（不碰剪贴板）；排除格式；不承诺还原 | 提供"仅复制不粘贴"模式 |
| R37 | 对话框实现/语言/版本差异 | 应用更新、中英系统、Win11 新版选择器 | 识别率下降、填入失败 | 结构化定位（类名/`ControlType`，不用文案）；兼容矩阵回归；失败静默降级 | 只保留拖出与复制路径 |
| R38 | 打包/运行时缓存 | `comtypes` 生成缓存目录不可写、隐藏导入缺失 | 宿主启动即崩 | `gen_dir` 指到数据目录；宿主启动自检并落日志；CI 冒烟（Win 真机） | 阶段 3 不上线，保留阶段 0/1 |
| R39 | 热键冲突/被占用 | 与其他软件同组合 | 热键无反应，用户以为坏了 | 注册失败返回 1409 时提示并引导改键；设置页展示当前占用状态 | 改键；或仅用浮窗按钮 |
| R40 | 需求/合规冲突 | 需求 §七"不做 hook"、隐私披露缺失、组织策略禁用 | 需求基线不自洽；上架/分发受阻 | 需求 v1.2 改写并留 ADR；隐私说明；默认关闭 | 能力 A 退回阶段 0（纯拖出） |

**回退总策略（数据零风险）**：

1. 全部能力由 `settings` 开关控制（`magnet_enabled`、`hotkey_enabled`、`hotkey_combo`），默认 `0`；关闭时**不装钩子、不注册热键、不创建窗口**。
2. 代码隔离在 `panels/` 下，删除目录 + 去掉入口菜单项即可回到 M6 状态。
3. **不涉及任何 schema 迁移、不改 `db.py`/`crypto.py`**，因此回退不触碰数据。
4. 提供"暂停自动化"总开关（后续可加托盘菜单 + 连按两次热键），用于演示、远程协助、排障场景。

---

## 10. 待裁决问题（需要产品/用户拍板）

| # | 问题 | 建议 |
|---|---|---|
| Q1 | 需求 §七"不做跟随资源管理器的进程 hook"是否改写为"不做注入式 hook，允许 out-of-context 事件钩子"？ | 改写，并在需求 v1.2 留痕 |
| Q2 | 能力 A 是否接受"填入并确认"而非"在列表里选中"？ | 接受；"定位"另做为一个独立按钮（`SHOpenFolderAndSelectItems`） |
| Q3 | 两项能力是否默认关闭、首次开启给出明确说明？ | 默认关闭 |
| Q4 | 热键冲突时是否只提示改键、不自动换键？ | 只提示（自动换键会让用户记不住） |
| Q5 | 剪贴板盒是否允许落盘？ | 先只做内存；落盘需独立 ADR（复用 `crypto.py`，但会引入敏感数据入库） |
| Q6 | 是否在 M7 前完成代码签名？ | 建议要；否则 R33 概率显著上升 |
| Q7 | 是否接受"主程序退出 = 热键/吸附失效"？ | 接受；另立"托盘最小化"任务再谈常驻 |

---

## 11. 附录：真机探针清单（先验假设，不改业务代码）

| # | 探针 | 验证内容 | 判据 |
|---|---|---|---|
| 1 | Accessibility Insights / Inspect.exe 扫 8 类对话框 | 类名、控件树、`AutomationId`、中英两套 | 能稳定区分「经典 / DirectUI / WinUI / 自绘」四类 |
| 2 | 最小 `SetWinEventHook` 脚本 | 能否收到 Chrome/Office/微信 的 `#32770` `SHOW` 事件 | 记录事件流，确认无洪泛、无漏报 |
| 3 | UIPI 验证 | 以管理员启动记事本后，钩子/`SendMessage`/`SendInput` 的行为 | 三者均静默失败 → 必须做提示降级 |
| 4 | DPI/多屏验证 | 150% + 双屏混合缩放下的 `EXTENDED_FRAME_BOUNDS` 与 Qt 逻辑坐标换算 | 小条位置误差 ≤ 2 px |
| 5 | 拖出验证 | 从 `NOACTIVATE` 置顶窗拖到 Chrome 上传框/Word 打开框/微信发送框 | 四个目标全部可落；小窗不抢焦点 |
| 6 | 热键 + 粘贴验证 | Word/Chrome/微信/记事本的粘贴成功率与焦点保持 | 各 10 次 ≥ 9 成功；目标不失焦 |
| 7 | 杀软验证 | Defender 对含 UIA+`SendInput` 的 onedir 包首次运行 | 无拦截；有拦截则记录具体启发式名称 |

---

## 12. 建议的 ADR 草案（供评审）

- **ADR-012（能力 A）**：磁力访问窗采用「拖出优先 + 事件钩子按需触发 + 结构化定位 + 降级金字塔」，明确**不做注入/远程 COM**，明确"填入并确认"语义，默认关闭。
- **ADR-013（能力 B）**：瞬态浮窗采用「`RegisterHotKey` + `NOACTIVATE` 浮窗 + 剪贴板粘贴（UIA 优先）」，明确**不使用低级键盘钩子**，明确"注入前前台校验"为强制约束，默认关闭。
- **ADR-014（边界）**：宿主进程不接入数据层（不 `import db/crypto`、不打开数据库），Flet ↔ 宿主只通过最小 IPC 交换小窗模型与开关状态；单实例互斥升级为前置依赖。
