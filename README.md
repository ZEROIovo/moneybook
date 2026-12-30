# MoneyBook — 学生向个人数据管理桌面应用

> Windows 桌面端 · Python 3 + Flet + SQLite + cryptography
> 需求版本：v1.1（2025 定稿）

一个面向学生的「轻量个人数据管理台」，把四件最常用的小事收进一个窗口：
**记账 / 库存 / 收藏夹 / 密码本**，外加一个可吸附屏幕边缘的**悬浮文件中转小窗**。

---

## 1. 功能一览

| 模块 | 能做什么 |
| --- | --- |
| **总览 Dashboard** | 本月生活费余额、预算进度条、超支 ⚠ 提示、低库存预警 |
| **记账 Ledger** | 收支记录增删、按月筛选、分类下拉（支出/收入各自一套）、月度收入/支出合计、预算设置、CSV 导出；M2 数据层已支持标签、凭证图片、分类软删除、分类占比、金额/日期校验 |
| **库存 Inventory** | 物品数量增减（±1 快捷按钮）、存放位置、低库存标记与预警计数 |
| **收藏夹 Bookmarks** | 收藏网站标题 / 链接，支持搜索，一键用系统浏览器打开 |
| **密码本 Secrets** | 主密码解锁后查看条目，密码以 `••••••` 显示，一键复制到剪贴板 |
| **悬浮文件中转小窗** | 由 PySide6 宿主承载（`panels/file_shelf.py`）：置顶、可拖动、松手吸附屏幕边缘、记住位置；拖入文件按内置规则归档到收藏夹·文件或库存附件（复制校验、同名重命名、可整批撤销） |

---

## 2. 环境要求

- **操作系统**：Windows 10 / 11（64 位）
- **Python**：3.10 及以上（开发验证用 3.12）
- **依赖**（见 `requirements.txt`）：
  - `flet==0.24.1`（锁定版本：0.21.2 没有 `page.window`；1.1.x 移除 `ft.app` / `ft.colors` / `ElevatedButton` / `Page.set_clipboard`，装到就起不来；0.24.1 是当前骨架零改动可运行的版本）
  - `cryptography>=42.0.0`
  - `PySide6-Essentials==6.8.1`（宿主：全局热键、快速记账输入条、悬浮文件中转小窗）

---

## 3. 安装与运行

### 3.1 首次准备

```bat
cd /d <你的 MoneyBook 目录>
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

### 3.2 启动

```bat
python main.py
```

首次启动会自动建好数据库与附件目录，并写入默认分类与默认设置，无需任何手工配置。
数据放在哪参见「7. 数据文件位置」：开发态在项目目录，打包态在用户应用数据目录。

### 3.3 打包成 exe（可选）

```bat
pyinstaller -F -w -n MoneyBook main.py
```

说明：

- `pages/` 是普通的 Python 包，PyInstaller 会随 `import` 自动收集，无需 `--add-data`。
- `-F` 单文件模式下，exe 运行时会把自身解压到 `%TEMP%\_MEIxxxx`，**该目录在进程退出时被删除**，所以数据库与附件不能放在那里。打包态代码会把数据写到用户应用数据目录 `%LOCALAPPDATA%\MoneyBook`（见第 7 节），因此重新打包、覆盖 exe 都不会丢数据。
- exe 可以放在任意目录，**不需要**把 `moneybook.db` 复制到 exe 旁边；升级程序也无需搬动数据。

---

## 4. 开机自启说明（v1.1 定稿：B 方案）

**自启 = 拉起主应用 `main.py`。**
悬浮小窗是主应用内的组件，**跟随主应用一起启动**，并在启动时按设置里的开关状态决定是否显示 —— 不是独立常驻进程，也不单独自启。

实现方式（`trayapi.py`）：

- 在 Windows 启动文件夹 `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup`
  写入 `MoneyBook.url`（指向同目录的 `MoneyBook.bat`）
- `MoneyBook.bat` 内容为 `cd /d "<项目目录>"` + `start "" "<python>" "main.py"`
- 关闭自启 = 删除该 `.url` 文件
- **非 Windows 平台调用这些函数时为安全空操作**，不会抛异常

---

## 5. 密码本安全条款

- 加密算法：**AES-256-GCM**，密钥派生 **PBKDF2-HMAC-SHA256，200,000 次迭代**
- 每条密文自带 salt / nonce，格式为 `base64(salt||nonce||ciphertext||tag)`，可独立解密
- **主密码本身不落盘**，只保存一个校验器（verifier）：启动时输入主密码，通过校验才解锁
- 闲置 **5 分钟自动锁定**（阈值 `setting.secret_auto_lock_sec`，可在 30–3600 秒之间调；**系统锁屏、休眠/挂起恢复**也会立即锁定）
- 密码默认遮罩 `••••••`：点「查看」后明文只显示 10 秒（5/10/30 可调）并倒计时，再点一次立即回遮
- 复制密码后 **30 秒（可调）条件清空剪贴板**：只有剪贴板内容仍是我们写入的那份才清
  - 自定义剪贴板格式 `MoneyBook.SecretToken` + 内存文本指纹双重证据；用户换过内容（文本不同 / 图片等非文本）**不清**
  - 读不到剪贴板（被其他程序占用）时**默认不清**，只提示「请手动清空」；`secret_clip_clear_on_unknown=1` 才恢复「读不到也盲清」的旧语义
  - 锁定密码本、退出程序时立即清空并取消计时；普通切页不清空、不取消计时
  - ⚠ 无法清除的副本：Windows 剪贴板历史（Win+V）、云同步、第三方剪贴板管理器、远程桌面剪贴板重定向；首次复制会提示一次
- 首次设置主密码时给出红色强提醒：**「主密码丢失 = 数据永久无法恢复」**，并提供「不再提醒」勾选项

> ⚠ 请务必牢记主密码。忘记主密码时，本程序**无法**也**不会**提供任何恢复途径。

---

## 6. 项目结构

```
moneybook/
├─ main.py              # Flet 主入口：底部导航 + 页面切换 + 快捷面板
├─ db.py                # SQLite 数据层：9 张表、全部 CRUD、备份/恢复
├─ crypto.py            # PBKDF2 密钥派生 + AES-256-GCM 加解密 + 主密码校验器
├─ settings.py          # KEY-VALUE 设置层（主题/语言/小窗位置/自启开关…）
├─ trayapi.py           # Windows 开机自启（.url → .bat）
├─ winapi.py            # M3 系统状态：全系统空闲秒数、锁屏检测（非 Windows 安全空操作）
├─ winclip.py           # M3 剪贴板：明文 + 一次性 token 的读写清（非 Windows 安全空操作）
├─ panels/              # PySide6 宿主（零 DB 依赖）：热键、快速记账输入条、悬浮文件中转小窗
│  ├─ host.py           # 宿主入口：一进程多窗 + IPC 分发
│  ├─ file_shelf.py     # 悬浮文件中转小窗（拖入 / 磁吸 / 置顶）
│  └─ shelf_geometry.py # 小窗吸附与多屏夹回（纯函数，可单测）
├─ ui/
│  ├─ __init__.py
│  ├─ nav.py            # 底部 dock：主题 tokens + Dock 组件
│  ├─ skin.py           # M2 皮肤 token（cutout / solid / paper）
│  ├─ components.py     # M2 通用组件（金色胶囊、入口面板、预算行…）
│  ├─ charts.py         # M2 分类占比图（环形 / 横向条形）
│  └─ budget_dialog.py  # M2 预算设置弹窗
├─ services/
│  ├─ __init__.py
│  ├─ backup.py         # zip 在线备份 / 原子还原
│  ├─ attachments.py    # 记账凭证图片落盘
│  ├─ ledger.py         # 记账表单校验与写库事务
│  ├─ secrets_session.py  # M3 密码本应用级会话 + 自动锁判据
│  └─ clipboard_guard.py  # M3 复制后三态判定 + 条件清空剪贴板
├─ pages/
│  ├─ __init__.py
│  ├─ dashboard.py      # 总览
│  ├─ ledger.py         # 记账
│  ├─ inventory.py      # 库存
│  ├─ bookmarks.py      # 收藏夹
│  └─ secrets.py        # 密码本
├─ utils/
│  ├─ __init__.py
│  ├─ export.py         # 记账导出 CSV（utf-8-sig）、数据库备份
│  └─ i18n.py           # 极简中英文本地化
├─ requirements.txt
├─ README.md
└─ 需求文档.md
```

---

## 7. 数据文件位置

数据目录由 `db.DATA_DIR` 决定，随运行形态切换：

| 运行形态 | 数据目录 |
| --- | --- |
| 开发态（`python main.py`） | 项目目录（`db.BASE_DIR`） |
| 打包态（`MoneyBook.exe`） | `%LOCALAPPDATA%\MoneyBook`；非 Windows 为 `$XDG_DATA_HOME/MoneyBook`（缺省 `~/.local/share/MoneyBook`） |

| 文件 / 目录 | 说明 |
| --- | --- |
| `moneybook.db` | 全部业务数据（SQLite，已启用 WAL） |
| `moneybook.db-wal` / `-shm` | WAL 日志（正常运行时存在，随连接关闭自动清理，**不要手删**） |
| `moneybook.db.bak` | 上一次成功还原前的稳定备份（由本次 `.bak.<run_id>` 提升而来） |
| `moneybook.db.bak.<run_id>` | 还原切换期间的本次唯一备份；仅在 marker 标记 `db_renamed` 后才用于恢复 |
| `moneybook.db.migrate-v<旧版本>.bak` | 升级前自动快照（如 `migrate-v1.bak`、`migrate-v2.bak`） |
| `moneybook.db.restore.tmp` | 还原临时库（校验/迁移完成后才切换；异常清理） |
| `attachments/` | 记账凭证图片（按 `YYYY/MM/` 分层，库里只存相对路径） |
| `attachments.bak/` | 上一次成功还原前的附件目录 |
| `attachments.bak.<run_id>/` | 还原切换期间的本次唯一附件备份 |
| `attachments.restore.tmp/` | 还原临时附件目录（同卷，最后一次 rename） |
| `moneybook_attachments/` | M1 及更早版本的附件目录名；启动时自动改名迁入 `attachments/`，两份都在时读取会回退旧目录 |
| `.restore-in-progress` | 还原 marker（`marker_version=2` / run_id / phase / db_renamed / att_renamed / 本事务路径）；兼容 5ebce89 旧 marker（无 run_id/flags，按稳定 `.bak` 回滚） |
| `*.restore-failed.<run_id>` | 恢复时被替换下来的新附件目录（保留待查，不静默删） |
| `moneybook-backup-YYYYMMDD-HHMM.zip` | `db.backup_to()` 缺省备份名 |

> 打包态不能把数据放 exe 目录：`-F` 单文件模式运行时解压在 `%TEMP%\_MEIxxxx`，退出即删。
> 测试/调试可用环境变量 `MONEYBOOK_DATA_DIR` 指向临时目录。

### 7.1 Schema 版本与迁移

数据库版本记录在 `PRAGMA user_version`：v1 = M0 之前的骨架库（未写版本号），v2 = M1 基建，
v3 = 分类唯一约束修正，v4 = 当前版本（分类软删除 + 账户索引）。
`db.init_db()` 启动时先用**只读连接**读 `user_version`：高于程序支持版本立即抛错、零写入；
随后建表、写入空库预设分类，最后进入 `db_migrations.run()`：

1. 预检版本（零写入）→ `BEGIN IMMEDIATE` → **锁后重读版本**；
   锁后版本 > 当前支持版本：直接抛错回滚，**绝不使用快照恢复**；
2. 用**第二连接**在锁内取快照 `moneybook.db.migrate-v<旧版本>.bak`（同一连接事务内不能 backup）；
3. 事务内 `ensure_columns` + 版本脚本 → 提交；
4. 失败只 `ROLLBACK`；仅当 rollback 失败或 rollback 后 `integrity_check` 不通过时，才用快照恢复。

v3 迁移（`_migrate_v2_to_v3`）：`ledger_category` 的唯一约束由 `name` 改为 `(name, type)`。
SQLite 无法直接修改约束，迁移在事务内重建表（复制全部行并保留 id），再补齐 14 条默认分类。
覆盖路径：新库直接 14 条；v1/v2 旧库升级后补回缺失的默认项（含收入「其他」）达到 14 条；
自定义分类保留且 id 不变。

v4 迁移（`_migrate_v3_to_v4`）：`ledger_category.is_active INTEGER NOT NULL DEFAULT 1`（软删除；
`ledger.category` 存的是分类名快照，删/改分类都不改写历史记录）+ `idx_ledger_account`
（账户/支付方式自动补全按 account 分组统计）。新库由 `create_all()` 直接带 `is_active`。

### 7.2 备份

`db.backup_to(dest=None)`：先 `wal_checkpoint(TRUNCATE)` 并断言无 `-wal` 残留，再用 SQLite
在线备份 API 生成一致快照，连同 `attachments/` 打成 zip（含 `manifest.json`，
`app_id=com.moneybook.desktop`；包内附件成员名仍为 `moneybook_attachments/`，兼容旧备份）。
`dest` 缺省为数据目录 `moneybook-backup-YYYYMMDD-HHMM.zip`；
`dest` 不允许等于或位于附件目录内。备份与还原互斥，第二个操作直接拒绝。

> WAL：`db.conn()` / `db.get_conn()` **先**无条件拒绝共享/UNC 路径，再设置 `PRAGMA
> journal_mode=WAL` 并读回实际模式。本地盘不支持 WAL 时降级为 `delete`，通过
> `db.journal_status()` 与 `logging.warning` 暴露 `JOURNAL_FALLBACK`。
> **映射网络盘在系统看来是本地盘，无法可靠识别**；如数据放在网络位置请使用 UNC 并在真机确认。
> 备份/还原按实际日志模式处理（非 WAL 时没有 `-wal`）。

### 7.3 还原原子性与崩溃恢复

`db.restore_from(src)` 不在现库上原地写：

1. 包内库/附件先解到临时位置，校验 `integrity_check`、`foreign_key_check`、`user_version`；
   zip 成员逐组件拒绝 `:`、盘符、`CON/NUL/COM1` 等保留名、尾随点/空格、上跳路径，
   并用 `abspath + commonpath` 兜底；同时限制条目数与解压体积；
2. 用 backup API 写成同卷 `moneybook.db.restore.tmp`，在临时库上完成 schema 迁移并复检；
3. 写 `.restore-in-progress`：记录本次 `run_id`、唯一 `.bak.<run_id>` 路径、
   `db_renamed` / `att_renamed` 标志；标志在 rename **前**置真，恢复时还要求路径存在；
4. 旧库/旧附件 rename 为唯一 `.bak.<run_id>`，临时文件一次 `os.replace` 上线；
   phase=`committed` 后才删除 marker，再把唯一备份提升为稳定 `.bak`；
5. 任一步失败立即回滚；`.bak` 清理失败会显式报错，不静默吞。进程被杀时，
   下次 `db.init_db()` 只按 marker 记录的本事务路径与标志恢复，**不会误用旧 `.bak`**；
   marker 损坏/为空时：主库存在则只清理 marker，主库缺失则明确报错。
   若标志为真但对应唯一备份缺失：主库/附件目录也缺失 → 抛错且不新建空库；
   主库/附件目录仍在 → 仅 warning 并保留唯一备份路径与 marker，等待人工处理。
   旧版 marker（无 `run_id`/flags）按 phase 与稳定 `.bak` 回滚；备份缺失且主库缺失同样抛错。

### 7.4 并发与进程内互斥

`services/backup.py` 的 `DATA_LOCK`（`threading.RLock`）包住备份、还原、崩溃恢复与
`db.init_db()` 迁移段；还原/备份使用非阻塞获取，第二个操作直接抛 `RestoreError`，
不会互相破坏。跨进程双开互斥（`CreateMutexW`，ADR-008/M7）仍未实现，运行期间请只开一个实例。

> 范围说明：**M1 只交付数据层（迁移 + 备份/还原服务）**，备份/还原 UI 入口另立任务。

### 7.5 记账数据层（M2）

M2 已同时交付数据层与记账页/仪表盘 UI（视觉见《M2-UI设计.md》v0.4）；数据层入口：

| 能力 | 入口 |
| --- | --- |
| 金额 / 日期 / 类型 / 月份校验 | `db.parse_amount`、`db.parse_date`、`db.parse_month`、`db.ValidationError` |
| 标签归一去重、账户归一 | `db.normalize_tags`、`db.normalize_account`；新增/编辑时自动调用 |
| 记录增删改查（含 `updated_at`） | `db.add_ledger`、`db.update_ledger`、`db.get_ledger`、`db.list_ledger(month/keyword/type_/category/tag)` |
| 账户 / 标签自动补全数据 | `db.list_accounts(limit)`、`db.list_tags(limit)`（按使用频次降序） |
| 凭证图片 | `services.attachments.save/resolve/delete`；库里只存相对路径，`db.delete_ledger(id, delete_file=False)` |
| 分类增删改 + 软删除 | `db.add_category`（同名软删分类会被重新启用）、`db.rename_category`、`db.delete_category`、`db.list_categories(include_inactive=)` |
| 月度预算 | `db.set_budget`、`db.clear_budget`、`db.get_budget`、`db.budget_status`（含 remaining / ratio / over） |
| 分类占比 | `db.category_share(month, type_)`；`db.category_breakdown` 保留 tuple 契约 |
| CSV 导出 | `utils.export.export_ledger_csv(dest, month=None)`（行数 = 记录数 + 1，`utf-8-sig`） |

> 月份筛选由 `date LIKE 'YYYY-MM%'` 改为 `date >= 当月1日 AND date < 次月1日`，走 `idx_ledger_date`；
> 2000 条记录下「切月（列表 + 汇总 + 占比）」实测 < 300 ms（`tests/test_m2_ledger.py::PerformanceTests`）。

### 7.6 Windows 真机验收命令（需 Windows 真机确认）

```bat
python -m venv .venv && .venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -m unittest discover -s tests -v
.venv\Scripts\python main.py
```

手工项：共享/UNC 路径应被明确拒绝（映射网络盘另测）；备份到 U 盘后还原，附件与分类完整；
还原过程中强杀进程后重启，数据应回到还原前且无 `.restore-in-progress` 残留；
在设置页读取 `db.journal_status()`，确认降级状态可见。
M2 手工项：记账页填 `0` / 负数 / 非数字 / 非法日期 → 出红色提示且列表不新增；
删除带图记录（默认保留图片）、`attachments/` 下文件仍在；Win10/Win11 资源管理器打开导出 CSV 中文不乱码。

---

## 8. 数据库表结构（简）

| 表 | 关键字段 |
| --- | --- |
| `ledger` | id, date, amount, type, category, account, tags, note, attachment, created_at, updated_at |
| `ledger_category` | id, name, type（expense/income）, is_default, is_active（v4 软删除）；`UNIQUE(name, type)`，收支各有「其他」 |
| `ledger_budget` | month（主键）、amount |
| `inventory` | id, name, quantity, unit, location, low_stock, note, created_at |
| `inventory_log` | 库存变动流水（外键级联删除） |
| `loan` | item_id, borrower, loan_date, due_date, returned, return_date, note |
| `bookmark` | id, title, url, description, icon, tags, created_at |
| `secret` | id, title, username, password(BLOB 密文), url, note, totp, created_at, enc_version |
| `setting` | key / value 键值对 |
| `panel_target` | id, path, label, sort（小窗常用目标文件夹） |

v2 新增索引：`idx_ledger_date`、`idx_ledger_month_type`、`idx_inventory_log_item`、`idx_loan_item`、`idx_secret_title`；
v4 追加 `idx_ledger_account`。

默认分类（学生向）：

- **支出**：餐饮、交通、购物、文具、娱乐、学习、话费、日用、其他
- **收入**：生活费、兼职、奖学金、红包、其他

> v3 起 `UNIQUE(name, type)`，收入/支出各保留一个「其他」，默认分类共 14 条（支出 9 / 收入 5）。
> 旧库升级会自动补回此前被 `UNIQUE(name)` 丢弃的收入「其他」。

---

## 9. 已知待办 / 待验证

以下项目在骨架代码中已写但需在 Windows 真机运行后确认或补齐：

1. **密码本自动锁定 / 剪贴板清除** —— M3 已接线（`services/secrets_session.py` 轮询闲置 + 锁屏 + 休眠恢复；`services/clipboard_guard.py` 三态条件清空），
   仍需 Windows 真机确认：锁屏、休眠唤醒、第三方程序占用剪贴板、Win+V 历史（需 Windows 真机确认）
2. **记账页 UI 的 Windows 真机手感** —— M2 已接入记账页（分类增删、预算、凭证图片、分类占比、CSV 导出），
   真机需确认中文输入法、文件选择器与图表悬停表现（需 Windows 真机确认）
3. **小窗文件拖入（on_drop）** —— 目前以 `on_hover` 占位，需按实际 Flet 版本补上拖拽事件
4. **小窗吸附屏幕边缘** —— `_snap_edge()` 已实现，尚未接入拖动回调
5. **剪贴板文本历史** —— 次要功能，尚未细化
6. **备份 / 还原 UI 入口** —— M1 只交付数据层，设置页按钮另立任务
7. **跨进程双开互斥** —— 进程内已有 `DATA_LOCK`（第二个还原会被拒绝）；`CreateMutexW` 属 ADR-008/M7，尚未实现
8. **备份/还原 UI 读取 `db.journal_status()`** —— 数据层已暴露降级状态，界面接入待 UI 任务

---

## 10. 常见问题

**Q：双击没反应 / 一闪而过？**
在项目目录打开 cmd，直接 `python main.py` 看报错。常见原因是缺依赖，执行 `pip install -r requirements.txt`。

**Q：数据存在哪？要不要备份？**
开发态在项目目录的 `moneybook.db`，打包态在 `%LOCALAPPDATA%\MoneyBook\moneybook.db`（见第 7 节）。建议定期备份该目录（含 `attachments/`）。

**Q：忘记主密码怎么办？**
**没有任何办法**恢复。这是设计使然，不是 bug。

**Q：小窗拖不动 / 位置没记住？**
请在 Windows 真机上验证 Flet 的窗口拖动事件支持情况（见上面「待办 3、4」）。

---

*本项目为个人学习用途，数据全部保存在本机，不联网、不上传。*
