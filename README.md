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
| **记账 Ledger** | 收支记录增删、按月筛选、分类下拉（支出/收入各自一套）、月度收入/支出合计、预算设置、CSV 导出 |
| **库存 Inventory** | 物品数量增减（±1 快捷按钮）、存放位置、低库存标记与预警计数 |
| **收藏夹 Bookmarks** | 收藏网站标题 / 链接，支持搜索，一键用系统浏览器打开 |
| **密码本 Secrets** | 主密码解锁后查看条目，密码以 `••••••` 显示，一键复制到剪贴板 |
| **悬浮小窗 FilePanel** | 文件中转站：暂存待整理的文件，批量勾选，**复制 / 移动** 双模式，选择目标文件夹，同名自动重命名，记住窗口位置并吸附屏幕边缘 |

---

## 2. 环境要求

- **操作系统**：Windows 10 / 11（64 位）
- **Python**：3.10 及以上（开发验证用 3.12）
- **依赖**（见 `requirements.txt`）：
  - `flet==0.24.1`（锁定版本：0.21.2 没有 `page.window`；1.1.x 移除 `ft.app` / `ft.colors` / `ElevatedButton` / `Page.set_clipboard`，装到就起不来；0.24.1 是当前骨架零改动可运行的版本）
  - `cryptography>=42.0.0`

> 小窗的「选择文件夹」功能依赖 Python 自带的 `tkinter`，Windows 官方安装包默认自带，无需额外安装。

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
- 闲置 **5 分钟自动锁定**（`pages/secrets.py` 中的 `AUTO_LOCK_SEC = 5*60`）
- 首次设置主密码时给出红色强提醒：**「主密码丢失 = 数据永久无法恢复」**，并提供「不再提醒」勾选项

> ⚠ 请务必牢记主密码。忘记主密码时，本程序**无法**也**不会**提供任何恢复途径。

---

## 6. 项目结构

```
moneybook/
├─ main.py              # Flet 主入口：侧边导航 + 页面切换 + 小窗开关
├─ db.py                # SQLite 数据层：9 张表、全部 CRUD、备份/恢复
├─ crypto.py            # PBKDF2 密钥派生 + AES-256-GCM 加解密 + 主密码校验器
├─ settings.py          # KEY-VALUE 设置层（主题/语言/小窗位置/自启开关…）
├─ trayapi.py           # Windows 开机自启（.url → .bat）
├─ filepanel.py         # 悬浮文件中转小窗（主应用内组件）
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
| `moneybook.db` | 全部业务数据（SQLite，**未启用 WAL**，使用默认回滚日志 `journal_mode=delete`） |
| `moneybook.db.bak` | 恢复数据库时的自动备份 |
| `moneybook_attachments/` | 记账凭证图片（库里只存相对路径） |

> 打包态不能把数据放 exe 目录：`-F` 单文件模式运行时解压在 `%TEMP%\_MEIxxxx`，退出即删。

> 为什么没有开 WAL：`db.get_conn()` 没有设置 `PRAGMA journal_mode`，实测为 `delete`；而 `backup_to()` / `restore_from()` 是直接复制主库文件，若启用 WAL 还需一并处理 `-wal` / `-shm` 的 checkpoint 与清理，属于数据层改动，留待后续里程碑，本文档按现状描述。

数据库备份/恢复由 `db.backup_to(dest)` / `db.restore_from(src)` 提供，
恢复前会自动把当前库备份为 `.bak`，避免误操作丢数据。

---

## 8. 数据库表结构（简）

| 表 | 关键字段 |
| --- | --- |
| `ledger` | id, date, amount, type, category, account, tags, note, attachment, created_at |
| `ledger_category` | id, name, type（expense/income）, is_default（无排序字段，按 id 排序） |
| `ledger_budget` | month（主键）、amount |
| `inventory` | id, name, quantity, unit, location, low_stock, note, created_at |
| `inventory_log` | 库存变动流水（外键级联删除） |
| `loan` | item_id, borrower, loan_date, due_date, returned, return_date, note |
| `bookmark` | id, title, url, description, icon, tags, created_at |
| `secret` | id, title, username, password(BLOB 密文), url, note, totp, created_at |
| `setting` | key / value 键值对 |

默认分类（学生向）：

- **支出**：餐饮、交通、购物、文具、娱乐、学习、话费、日用、其他
- **收入**：生活费、兼职、奖学金、红包、其他

---

## 9. 已知待办 / 待验证

以下项目在骨架代码中已写但需在 Windows 真机运行后确认或补齐：

1. **密码本自动锁定定时器** —— `AUTO_LOCK_SEC` 常量已定义，闲置 5 分钟自动锁的回调尚未接线
2. **分类自定义增删 / 预算设置 UI** —— 数据层已就绪，界面目前只展示汇总
3. **小窗文件拖入（on_drop）** —— 目前以 `on_hover` 占位，需按实际 Flet 版本补上拖拽事件
4. **小窗吸附屏幕边缘** —— `_snap_edge()` 已实现，尚未接入拖动回调
5. **剪贴板文本历史** —— 次要功能，尚未细化

---

## 10. 常见问题

**Q：双击没反应 / 一闪而过？**
在项目目录打开 cmd，直接 `python main.py` 看报错。常见原因是缺依赖，执行 `pip install -r requirements.txt`。

**Q：数据存在哪？要不要备份？**
开发态在项目目录的 `moneybook.db`，打包态在 `%LOCALAPPDATA%\MoneyBook\moneybook.db`（见第 7 节）。建议定期备份该目录（含 `moneybook_attachments/`）。

**Q：忘记主密码怎么办？**
**没有任何办法**恢复。这是设计使然，不是 bug。

**Q：小窗拖不动 / 位置没记住？**
请在 Windows 真机上验证 Flet 的窗口拖动事件支持情况（见上面「待办 3、4」）。

---

*本项目为个人学习用途，数据全部保存在本机，不联网、不上传。*
