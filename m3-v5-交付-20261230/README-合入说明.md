# MoneyBook M3 v5 交付说明（六个提交）

- 来源分支：`m3/v5-services`（本地分支，**未推送到 GitHub**）
- 分支 HEAD：`bc490e2`（`feat(m3): 快速记账输入条 chip 支持 Tab 切换分类/账户`）
- 合入基线：`a1d43e4`（`docs(m3): 新增 M3 集成分支交接文档`）
- 提交数：6（`a1d43e4..m3/v5-services`）
- 整理日期：2026-12-30
- 验证环境：Python 3.12 + `requirements.txt`，Linux 容器内单测；图形界面与 Windows 集成能力仍需真机验收

---

## 1. 六个提交分别做了什么

| 序号 | 提交 | 标题 | 内容 |
| --- | --- | --- | --- |
| 1 | `5ffe8d1` | `feat(m3): 补 schema v5 四张表的数据层与服务层` | schema v5 四张表（`todo` / `bookmark_file` / `inventory_attachment` / `archive_log`）的 CRUD、校验与索引；新增 `services/archive.py`（先复制校验再提交、`batch_id` 整批撤销、保留期清理）；48 例单测 |
| 2 | `d8810c8` | `feat(m3): 新增正式设置页并接入导航` | `pages/settings.py`：节奏条口径/公式、密码本查看与剪贴板时长、自动锁阈值、`archive_*` 设置、整库备份/还原、`journal_status()` 降级提示；`main.py` 底栏注册第 6 个 Tab；13 例单测 |
| 3 | `875a0e0` | `feat(m3): 小窗迁移到 PySide6 宿主，实现磁吸与拖入归档` | 删除 Flet 版 `filepanel.py`，新增 `panels/file_shelf.py`（拖入确认卡、磁吸、几何上报）、`panels/shelf_geometry.py`、`services/drop_rules.py`、`services/shelf_service.py`；IPC 扩 `shelf_*` / `archive_result` / `drop_received`；38 例单测 |
| 4 | `1e058d4` | `feat(m3): 归档撤销入口——拖入 toast 撤销 + 归档记录视图` | `services/archive.py` 新增 `retention_days()` / `within_retention()`；新增 `ui/archive_view.py`（单条/整批撤销、已撤销状态、保留期校验）；拖入成功 toast 带「撤销」；设置页新增「归档记录与撤销」入口；28 例单测 |
| 5 | `c3cef98` | `feat(m3): v5 页面接线——收藏夹文件、库存附件、仪表盘待办小组件` | 收藏夹页「收藏夹文件」面板、库存页附件弹窗、仪表盘待办小组件；`components.open_path()`；14 例单测 |
| 6 | `bc490e2` | `feat(m3): 快速记账输入条 chip 支持 Tab 切换分类/账户` | `services/quick_entry.py` 新增 `ChipCycle` / `options_for` / `apply_overrides`，`parse()` 支持 `category_override` / `account_override`；输入条 Tab 切分类↔账户、↑↓ 改值、IME 组合期间 Tab 放行；提交 payload 带手动选择并主程序重算；19 例单测 |

合计新增 61 例单测，全量 403 例通过。

---

## 2. 两种合入方式

### 方式 A：从 bundle 取分支（推荐）

```bash
cd /path/to/moneybook

# 1. 校验 bundle（应输出 the bundle is okay）
git bundle verify /path/to/moneybook-m3-v5-services.bundle

# 2. 把分支取到本地（bundle 内含从根到 bc490e2 的完整历史）
git fetch /path/to/moneybook-m3-v5-services.bundle m3/v5-services:m3/v5-services

# 3. 切过去看提交（应看到上面六个提交，HEAD = bc490e2）
git switch m3/v5-services
git log --oneline a1d43e4..m3/v5-services
```

若目标仓库已有同名分支，把第 2 步的目标名换成 `m3/v5-services-review` 之类的临时名字，再用 `git merge` / `git cherry-pick` 决定怎么进 main。

也可以直接 clone 这个 bundle（里面同时带 `HEAD` 与 `refs/heads/m3/v5-services`，clone 后就在 `bc490e2`）：

```bash
git clone /path/to/moneybook-m3-v5-services.bundle moneybook-m3
cd moneybook-m3 && git log --oneline a1d43e4..HEAD
```

### 方式 B：`git am` 打补丁

补丁按提交顺序编号，**必须按 0001 → 0006 顺序应用**（后面的补丁依赖前面的改动）。

```bash
cd /path/to/moneybook

# 1. 从基线拉一个临时分支
git switch -c m3/v5-services-from-patches a1d43e4

# 2. 依次打补丁（-3 允许三方合并，遇到上下文偏移时更好用）
git am -3 /path/to/patches/*.patch

# 3. 与 bundle 分支比对（应无输出）
git diff m3/v5-services
```

只想先看能不能干净应用：

```bash
git switch -c try-am a1d43e4
git apply --check /path/to/patches/0001-feat-m3-schema-v5.patch
# --check 只能验证「当前工作区」；校验后续补丁要先应用前一个：
git am -3 /path/to/patches/*.patch
```

补丁编号与提交对应：

| 补丁文件 | 提交 |
| --- | --- |
| `patches/0001-feat-m3-schema-v5.patch` | `5ffe8d1` |
| `patches/0002-feat-m3.patch` | `d8810c8` |
| `patches/0003-feat-m3-PySide6.patch` | `875a0e0` |
| `patches/0004-feat-m3-toast.patch` | `1e058d4` |
| `patches/0005-feat-m3-v5.patch` | `c3cef98` |
| `patches/0006-feat-m3-chip-Tab.patch` | `bc490e2` |

文件名里的英文片段是 `git format-patch` 的默认命名（中文标题会被去掉，标题本身完整保留在每个补丁的 `Subject:` 里，`git am` 后会还原成中文提交标题）。

---

## 3. 合入后的验证

```bash
# Linux / macOS
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests

# Windows
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -m unittest discover -s tests
```

预期结果：

```text
Ran 403 tests in ~25s

OK
```

桌面程序启动（图形界面需 Windows 真机确认）：

```bash
python main.py          # Windows 用 .venv\Scripts\python main.py
```

图形与系统集成项（热键、输入条 IME、剪贴板清空、自动锁、小窗磁吸/拖入、归档 toast 撤销、
设置页与 v5 页面观感、PyInstaller 双 target 打包）见 `docs/M3-交接.md` 第 5 节清单，均需 Windows 10/11 真机逐项打勾。

---

## 4. 未推送声明

这六个提交目前**只存在于本地**：`origin`（GitHub `ZEROIovo/moneybook`）上没有
`m3/v5-services` 分支，也没有对应的提交。发布前需要二选一：

- 按方式 A/B 合入后再自行 `git push`；
- 或直接在拥有该分支的机器上 `git push origin m3/v5-services`。

本目录下的 bundle、补丁与说明**不要提交进仓库**；合入完成后可直接删除该目录。
