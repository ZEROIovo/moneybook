# MoneyBook 下载页部署说明（VPS + Caddy）

> 本文只描述步骤，**尚未实际部署**。等 SSH 凭据与 DNS 就绪后再执行。
> 站点根：`/var/www/moneybook`　域名：`ilovemaomao.xyz`　VPS：`207.148.99.196`
> 服务器 80 端口已有 Caddy；HTTPS 直接访问 IP 报证书错误属正常，域名解析后 Caddy 会自动签发。

## 1. 当前状态与待补信息

| 项 | 状态 |
| --- | --- |
| 静态站源码 | 已完成，位于仓库 `site/`（无构建步骤，纯 HTML/CSS/JS） |
| Caddy 示例 | 已完成，见 `deploy/Caddyfile` |
| 域名 | `ilovemaomao.xyz`，DNS 尚未指向 VPS |
| VPS IP | `207.148.99.196` |
| SSH | **待提供**：云沙箱访问 22 端口超时，需要 SSH 端口 / 登录用户 / 认证方式，或改用 Vultr 控制台 |
| 部署 | **未执行**，等凭据与 DNS |

需要用户补充：

1. SSH 端口、登录用户（如 `root` 或带 sudo 的普通用户）、密钥或密码方式；
2. 确认可修改 `ilovemaomao.xyz` 的 DNS（A 记录）；
3. 可选：ACME 通知邮箱（不填不影响 Caddy 自动签发）。

## 2. DNS 记录

在域名服务商处添加（若已有旧 A / AAAA 记录请先删除）：

| 类型 | 主机记录 | 值 | TTL |
| --- | --- | --- | --- |
| A | `@` | `207.148.99.196` | 300（验证期，稳定后可改 3600） |
| CNAME | `www` | `ilovemaomao.xyz` | 300 |

- 若使用 Cloudflare：首次签发证书时建议先用「DNS only（灰云）」，证书成功后再按需开启代理，并把 SSL 模式设为 **Full (strict)**。
- 验证解析：

```bash
dig +short ilovemaomao.xyz
dig +short www.ilovemaomao.xyz
```

两处都应返回 `207.148.99.196`（`www` 可能显示 CNAME 目标）。

## 3. 上传静态文件

在仓库根目录执行；把 `SSH_PORT`、`SSH_USER` 换成实际值：

```bash
# 1) 建目录并交给登录用户（首次）
ssh -p SSH_PORT SSH_USER@207.148.99.196 'sudo mkdir -p /var/www/moneybook && sudo chown -R $USER: /var/www/moneybook'

# 2) 同步站点（--delete 会清理远端旧文件；site/ 内只有公开文件）
rsync -avz --delete -e 'ssh -p SSH_PORT' site/ SSH_USER@207.148.99.196:/var/www/moneybook/

# 3) 上传 Caddyfile 到临时位置，避免直接覆盖线上配置
scp -P SSH_PORT deploy/Caddyfile SSH_USER@207.148.99.196:/tmp/moneybook.Caddyfile
```

`site/` 内容即发布内容：`index.html`、`404.html`、`assets/`、`CNAME`。仓库根目录的 `deploy/` 不会上传。
`CNAME` 仅为 GitHub Pages 备用，放在 VPS 上无副作用，也可删除。

权限（Caddy 以 `caddy` 用户读取，目录需可进入）：

```bash
sudo find /var/www/moneybook -type d -exec chmod 755 {} \;
sudo find /var/www/moneybook -type f -exec chmod 644 {} \;
```

## 4. 配置 Caddy 与自动 HTTPS

登录 VPS 后：

```bash
# 备份现有配置
sudo cp /etc/caddy/Caddyfile /etc/caddy/Caddyfile.bak.$(date +%F-%H%M)

# 首次部署且没有其他站点：直接替换
sudo cp /tmp/moneybook.Caddyfile /etc/caddy/Caddyfile

# 若已有其他站点：改为追加站点块（不要重复全局选项块）
# sudo tee -a /etc/caddy/Caddyfile < /tmp/moneybook.Caddyfile

# 校验并热加载
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
sudo systemctl status caddy --no-pager
```

Caddy 发现域名解析到本机后，会自动通过 80/443 完成 ACME 验证并签发、续期证书，无需 certbot。
证书签发期间可看日志：

```bash
sudo journalctl -u caddy -f
```

## 5. 防火墙

```bash
sudo ufw status
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
```

同时确认 Vultr 控制台的 Firewall Group 放行 TCP 80 / 443；否则外网仍无法访问或签发失败。

## 6. 上线验收

```bash
curl -I http://ilovemaomao.xyz                 # 301/308 跳 HTTPS
curl -I https://ilovemaomao.xyz                # 200
curl -I https://ilovemaomao.xyz/assets/css/style.css  # 200
curl -s -o /dev/null -w '%{http_code}\n' https://ilovemaomao.xyz/no-such-page  # 404
curl -I https://www.ilovemaomao.xyz            # 301 到主域
```

再检查：

- 浏览器地址栏证书有效、颁发者为 Let's Encrypt；
- 首页无 404 资源（DevTools → Network）；
- 手机宽度（375 / 390 / 414）无横向滚动，导航菜单可展开；
- 下载按钮为「即将上线」禁用态，GitHub Releases 链接可打开。

## 7. 回滚

```bash
sudo cp /etc/caddy/Caddyfile.bak.YYYY-MM-DD-HHMM /etc/caddy/Caddyfile
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

## 8. 本地预览

```bash
cd site
python3 -m http.server 8000
```

打开 `http://localhost:8000/`。这是纯静态站，不需要安装依赖或构建。
