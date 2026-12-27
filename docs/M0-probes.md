# M0 · 小窗选型定案留档（ADR-011）

> 对应《架构设计与实施计划》v1.1：4.2.6 探针、ADR-011、M0/M6/M7 验收、风险 R26–R32。
> 本文件只记录「选型定案」阶段的证据与结论，不含小窗业务实现（M6 才落地 `panels/`）。
> 结论状态标记：`PASS` = 已在当前环境验证；`WIN-TBD` = 需 Windows 真机确认；`N/A` = 不适用。

## 1. 版本定案

| 组件 | 锁定写法 | 实测/建议版本 | 选择理由 |
|---|---|---|---|
| Flet（主程序） | `flet==0.24.1` | 0.24.1 | 文档 10.1：当前骨架零改动可运行的最后一个稳定版；小窗改由 Qt 宿主承载后，升级 0.28+ 无诱因。本机装包确认 0.24.1 **自带** `flet/bin` 下的 Flutter 桌面客户端与 `flet/web` 资产，无需额外 `flet-desktop` 子包。 |
| PySide6（小窗宿主） | `PySide6-Essentials==6.8.1` | 6.8.1 + shiboken6 6.8.1 | 文档 10.1 给定版本。`PySide6-Essentials` 是官方最小子集（QtCore/QtGui/QtWidgets），不含 WebEngine/Addons，直接对应 R27「只带必要 Qt 模块」；6.8 为 LTS 系列、PyInstaller 官方钩子覆盖完善。 |
| cryptography | `cryptography>=42.0.0,<50` | 49.0.0 | 文档 10.1 建议加上界；本机实测 49.0.0 可用，仅用 `AESGCM`。 |

验证命令与结果：

```
$ python -m venv .venv && .venv/bin/pip install -r requirements.txt
$ .venv/bin/pip check
No broken requirements found.            # PASS（M0 验收 1）
```

> 说明：沙箱为 Python 3.13.5；团队基准是 3.10+（开发验证 3.12）。三处依赖均可安装，仅 GUI 渲染不可用（见第 4 节）。

## 2. 探针 1：Flet 0.24.1 多窗口证伪（PASS）

脚本：[probe_flet_multi_window.py](../scripts/probes/probe_flet_multi_window.py)

```
.venv/bin/python scripts/probes/probe_flet_multi_window.py          # 离线证伪，退出码 0 = 已证伪
.venv/bin/python scripts/probes/probe_flet_multi_window.py --gui    # 按 4.2.6 原文启动，需可渲染桌面
```

沙箱实测输出（摘录）：

```
flet 版本：0.24.1 / flet_core 0.24.1
  [FAIL] Window 不是 Control —— 无法通过 page.add() 创建第二个原生窗口
  Window.__init__ 签名：(self, page: 'Page')
  flet 顶层 window 相关符号：['Window', 'WindowDragArea', 'WindowEvent', ...]
  Page 上 window 相关属性：['on_window_event', 'window', 'window_bgcolor', ...]   # 无 open_window / windows
  Window.transparent: 无     Window.corner_radius: 无     Window.opacity: 有
```

结论：**Flet 0.24.1 的 `Window` 是 `Page` 的属性代理（必须绑定唯一 page），不存在创建第二个原生窗口的 API**，且无逐像素半透明/圆角能力。证伪成立，ADR-011 选型依据有效，R09/R10 的「已被 ADR-011 消除」成立。

- 证据等级 A（本机装包反射核对）。
- 待办（WIN-TBD）：Windows 真机执行 `--gui` 复现报错并截图，作为 M0 验收 7 的附件，文件名建议 `docs/probes/probe1-flet-window-error.png`。

## 3. 探针 2：PySide6 独立浮窗（部分 PASS，7 判据需真机收尾）

脚本：[probe_pyside6_floating_card.py](../scripts/probes/probe_pyside6_floating_card.py)

```
.venv/bin/python scripts/probes/probe_pyside6_floating_card.py --logic-only      # 只跑吸附几何纯逻辑（无需 Qt）
.venv/bin/python scripts/probes/probe_pyside6_floating_card.py --selftest --screenshot out.png
.venv/bin/python scripts/probes/probe_pyside6_floating_card.py --screenshot desktop.png --auto-close 15000
```

判据对照（4.2.6 的 ①–⑦）：

| # | 判据 | 探针里的实现 | 沙箱状态 | Windows 真机 |
|---|---|---|---|---|
| ① | 无系统标题栏/边框 | `FramelessWindowHint` | 逻辑已具备（标志位） | 目视 WIN-TBD |
| ② | 圆角抗锯齿 + 半透明见壁纸 | `WA_TranslucentBackground` + `QPainterPath.addRoundedRect(18)` + `QColor(255,255,255,209)` | 离屏像素断言未跑（Qt 无法加载） | `--selftest` 断言 corner_a=0 / center_a≈209 + 目视 WIN-TBD |
| ③ | 始终置顶 | `WindowStaysOnTopHint` + `Qt.Tool` | 标志位已具备 | 目视 WIN-TBD |
| ④ | 拖动跟手 | `windowHandle().startSystemMove()`，失败回退手动拖动 | 调用链已具备 | 目视 WIN-TBD |
| ⑤ | 边缘 24 px 吸附 | `snap_values()`：吸附 + `availableGeometry` 钳制 | **PASS**（`--logic-only` 5 用例全过） | 拖到四边目视 WIN-TBD |
| ⑥ | 资源管理器拖入文件 | `dragEnterEvent`/`dragMoveEvent`/`dropEvent` + `urls()` | 合成事件断言未跑（Qt 无法加载） | `--selftest` 断言 + 实拖 WIN-TBD |
| ⑦ | 任务栏无图标 | `Qt.Tool`（Windows 下不进任务栏/Alt-Tab） | 标志位已具备 | 目视 WIN-TBD |

沙箱已跑通的纯逻辑（`--logic-only`，退出码 0）：

```
[snap][ok] 左边缘 5px → 吸附到 0
[snap][ok] 右边缘超出 → 吸附并钳制
[snap][ok] 上边缘 3px → 吸附到 0
[snap][ok] 下边缘 → 吸附到 1040-220
[snap][ok] 远离边缘 → 不移动
```

未能执行的部分：`import PySide6.QtWidgets` 在沙箱内失败——`ImportError: libEGL.so.1: cannot open shared object file`，且本环境无 `apt` 权限、无 `gcc`，无法补装/桩接 GL 库。这与文档 4.2.6 的注记（缺 `libEGL.so.1`，Qt 无法渲染）一致，**不是探针代码问题**，故 ②⑥ 的像素/事件断言与 ①③④⑦ 的观感统一留待 Windows。

与文档代码片段的两处主动增强（不改方案，只补 R31/健壮性）：
1. 4.2.6 的 `mouseReleaseEvent` 只对左上角做吸附、不做钳制；探针改为「吸附 + 始终钳制进 `availableGeometry`」，对应 R31（多屏/DPI 变更不越界）。
2. `startSystemMove()` 在远程桌面等场景可能返回 False；探针加手动拖动兜底，避免「窗口拖不动」。

## 4. 双 target 打包草案（`.spec`）

文件：[MoneyBook.spec](../MoneyBook.spec)（草案；`*.spec` 原本被 `.gitignore` 忽略，已加 `!MoneyBook.spec` 例外）。

| target | 入口 | 说明 |
|---|---|---|
| `MoneyBook.exe` | `main.py` | onedir，`console=False`，`collect_all("flet")` + 许可文件；排除 PySide6 等 40 项重模块 |
| `MoneyBookPanels.exe` | `scripts/probes/probe_pyside6_floating_card.py`（**M6 改为 `panels/host.py`**） | onedir，只带 QtCore/QtGui/QtWidgets；`_prune_qt_plugins()` 只保留 platforms/styles/imageformats/iconengines/generic/platformthemes 插件 |

关键取舍：
- **onedir**（R02：onefile 会把 DB 写进临时目录，退出即丢）；
- `upx=False`（R27：UPX 压缩易触发杀软误报）；
- Qt 模块靠 PySide6 官方钩子按 import 自动收集，本 spec 只做「排除 + 插件裁剪」，最终裁剪清单在 M7 用体积实测复核（目标合计 ≤ 240 MB）；
- 许可：`THIRD_PARTY_NOTICES` + `LICENSES/LGPL-3.0.txt`、`LICENSES/GPL-3.0.txt` 随两个 target 一起分发（LGPLv3 合规：动态链接、未修改 Qt 源码、可替换 DLL）。

沙箱校验（无 `binutils/objdump`，PyInstaller 装不上，故用桩模块 `Analysis/PYZ/EXE/COLLECT` 跑一遍 spec 的 Python 逻辑）：

```
Analysis 调用：
  {'script': '.../main.py', 'n_datas': 5, 'n_hidden': 8, 'n_excludes': 40}
  {'script': '.../probe_pyside6_floating_card.py', 'n_datas': 3, 'n_hidden': 3, 'n_excludes': 12}
EXE 目标： ['MoneyBook', 'MoneyBookPanels']
PRUNE_OK        # 裁剪函数：sqldrivers/multimedia 插件被丢弃，platforms/imageformats 保留
SPEC_LOGIC_OK
```

Windows 构建（WIN-TBD）：

```
pyinstaller MoneyBook.spec --noconfirm
dist\MoneyBook\MoneyBook.exe            # 主程序
dist\MoneyBookPanels\MoneyBookPanels.exe  # 双击应出现无边框圆角半透明小窗（不接业务）
```

## 5. `.gitignore` 变更

- 新增 `.attachments/`（上传素材）、`moneybook_attachments/`（凭证图片，R23）、`attachments/`；
- 新增 `!MoneyBook.spec`，让双 target 打包脚本能入库，仍保留 `build/`、`dist/`、`*.exe` 忽略。

## 6. 状态汇总

已在 Linux 沙箱验证（PASS）：
1. `pip install -r requirements.txt` + `pip check` 无冲突；
2. 探针 1 证伪成立（反射证据）；
3. 探针 2 吸附/钳制 5 个几何用例；
4. 两个探针 `compileall` 通过；spec 双 target 逻辑与插件裁剪函数经桩校验通过。

需 Windows 真机确认（WIN-TBD）：
1. 探针 1 `--gui` 报错复现 + 截图；
2. 探针 2 七项判据（`--selftest` 的 ②⑥ 像素/事件断言 + ①③④⑦ 目视 + 实拖文件）；
3. `pyinstaller MoneyBook.spec` 打出两个 exe、宿主双击出小窗；
4. 半透明在远程桌面/禁用合成下的退化（R30）、多屏 DPI 换屏后的钳制（R31）——属 M6 范围，先行记录。
