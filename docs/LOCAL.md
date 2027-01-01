# 本机部署

管理台在本机通过 HTTPS 打开。飞书长连接、SparkX 查询、DeepSeek 分析和 Skills 同步都由本机主动联网，路由器可以保持现有设置。要准点通知，主机和 Docker 需要保持运行，并能访问飞书、SparkX、DeepSeek 和 GitHub。[飞书长连接说明](https://open.feishu.cn/document/server-side-sdk/python--sdk/handle-events)

## 可选的办公网免密访问

默认所有入口都要求所有者口令。启用后，**该网段能直连管理台的设备都拥有完整管理权限**。访客网络应与办公网隔离。公网域名入口仍需原口令。

仅在独立的内网 HTTPS 反向代理上使用。以下地址是示例。

- 控制台服务设置 `CONSOLE_PUBLIC_URL=https://192.168.10.20:19441`，`CONSOLE_LAN_GATEWAY=192.168.10.1/24`。后者填写实际网关和前缀，支持 /24 到 /30 的私有 IPv4 网段。网关和服务器自身不能免密。
- `CONSOLE_FORWARDED_ALLOW_IPS` 只填直连控制台的单个代理 IP，该地址须在办公网段之外。控制台后端端口不对外发布。[Uvicorn 代理设置](https://uvicorn.dev/settings/#http)
- 最后一跳 Nginx 分别将 `X-Real-IP`、`X-Forwarded-For` 覆写为 `$remote_addr`，将 `X-Forwarded-Proto` 设为 `https`。保留原始连接来源，禁止拼接客户端传入的地址。公网请求须由被排除的服务器或办公网段外的独立代理转入。不要从办公网其他地址反代公网流量。[Nginx 请求头设置](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_set_header)

进入 `/console/` 时签发独立内网会话。接口每次重新判定来源，写操作仍须通过同源和 CSRF 校验。上线前分别验证内网进入、域名跳转登录和携带内网 Cookie 访问域名接口返回 401。修改网关、地址或代理后需重新验收。清空 `CONSOLE_LAN_GATEWAY` 并重新创建控制台服务即可关闭免密。

## 第一次启动

准备 Git、Python 3.8 或更新版本，以及 Docker Compose 2.24.4 或更新版本。Windows 使用 Docker Desktop 的 Linux 容器模式。在本机新目录运行以下命令。Windows 若只安装了 Python 启动器，可用 `py -3` 代替 `python`。

```sh
git clone https://github.com/zerlinpi/JX-Alert-System.git jx-alert-local
cd jx-alert-local
python scripts/init_local.py
docker compose config -q
docker compose run --rm --no-deps --build console python /app/scripts/setup_console_owner.py
docker compose up -d --build local-https
```

初始化脚本创建本地专用 `.env`，生成数据库口令，并选择 `jx-local` 项目和本机配置。已有 `.env` 时会停止。启动管理台前，`docker compose run` 会提示设置至少 16 个字符的所有者口令。口令只需初始化一次。首次启动只运行管理台、HTTPS、应用和数据库，云端可以继续照常发送。

## 在本机打开管理台

下面的命令从刚启动的本机 Caddy 导出**公开根证书**。在 Windows PowerShell 里将它加入当前用户信任的根证书。操作系统可能弹出信任确认框。[Caddy 本地 HTTPS](https://caddyserver.com/docs/running#local-https-1) · [Windows 证书导入说明](https://learn.microsoft.com/en-us/powershell/module/pki/import-certificate)

```powershell
docker compose cp local-https:/data/caddy/pki/authorities/local/root.crt ./jx-local-root.crt
Import-Certificate -FilePath .\jx-local-root.crt -CertStoreLocation Cert:\CurrentUser\Root
```

Linux 桌面同样用第一条命令导出证书。Ubuntu 或 Debian 可执行以下命令。使用独立证书库的浏览器，可在其「证书颁发机构」中导入这份证书并信任其签发的网站证书。

```sh
sudo install -m 0644 jx-local-root.crt /usr/local/share/ca-certificates/jx-alert-local.crt
sudo update-ca-certificates
```

重开浏览器，在部署这台电脑上访问 [本机管理台](https://localhost:8443/console/)。地址固定为 `localhost:8443`，与证书和登录校验一致。进入「SparkX 连接」和「DeepSeek 与机器人」，分别保存 Token 和 API Key，测试连接。「店铺与运营」可以刷新店铺，「通知与报告 → 预览」可以生成真实数据报告，预览会使用 DeepSeek 额度。生成日报预览不需要飞书凭据。

## 切换正式通知

1. 在本机用编辑器打开项目的私有 `.env`，填入同一飞书应用的 `FEISHU_APP_ID` 和 `FEISHU_APP_SECRET`。保留 `FEISHU_DAILY_REPORT_CHAT_ID=reports`，执行 `docker compose up -d local-https` 让配置生效。确认机器人已加入目标群，在「通知与报告」选择通知群及负责人，在「店铺与运营」核对运营映射。
2. 使用现有云端应用时，先核对云端当天已发送的日报和复盘，选好交接时点，再停止云端的 `scheduler` 和 `bot`。本机新库与云端分别记录发送结果，同时运行可能重复发日报。同一飞书应用的多条长连接也会分流提问。需要沿用历史发送记录、旧 Excel 和映射时，先安排数据库及应用数据的备份、恢复和核对。
3. 将本机 `.env` 内的 `APP_DRY_RUN` 改为 `false`，将 `FEISHU_ENABLED`、`SCHEDULER_ENABLED` 和 `FEISHU_BOT_ENABLED` 改为 `true`。飞书应用需已发布 `im.message.receive_v1` 长连接事件及所用的群聊、私聊和发消息权限。[飞书机器人配置](FEISHU_BOT.md)
4. 启动服务并核对运行状态。首次上线可私聊机器人，再到管理台查看下一次定时任务及实际发送结果。

```sh
docker compose up -d --build local-https scheduler bot
docker compose ps
```

需要切回云端时，先在本机执行 `docker compose stop scheduler bot`，核对最近一次发送记录，再恢复云端这两个服务。数据库、Excel、登录凭据和 Caddy 证书存放在本机项目的 Docker 数据卷中。日常停机可使用 `docker compose --profile scheduler --profile bot stop` 保留这些卷。
