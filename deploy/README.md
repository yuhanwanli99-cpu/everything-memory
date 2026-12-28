# Everything 服务器运行手册

当前启用[双机复制与自动接管](./HA.md)。QQ、网页和 MCP 共享当前写入节点的 `/var/lib/everything/personal.sqlite3`。安装目录为 `/opt/everything`，其中 `data` 指向状态目录，升级时保留它和 `models/`、`.venv/`。备机有独立的实时副本及加密历史快照。

## 日常使用

- QQ 官方机器人处理单聊文字消息。用户需在[跨端身份](http://127.0.0.1:18428/#companion)验证本人会话后才能读写个人记忆。未确认的访客只能进行单轮对话，仍会消耗 OpenCode Go 额度。服务器 QQ 小号的[好友私聊授权](../integrations/server-qq/README.md)独立管理。
- 在这台 Windows 电脑运行 [Personal.cmd](../Personal.cmd)，打开[个人库](http://127.0.0.1:18428/)。[QQ.cmd](../QQ.cmd) 打开[状态面板](http://127.0.0.1:18428/#qq)。隧道自行重连，网络恢复后可刷新。关机或 [Stop.cmd](../Stop.cmd) 不会关闭服务器上的 QQ。
- [MCP 页面](http://127.0.0.1:18428/#mcp) 提供多种只读配置。项目级 `.codex/config.toml` 调用 `deploy/ha_client.py`，新连接自动探测提供服务的节点。已运行的 Agent 如缓存旧配置，需要重载 MCP。
- 账号已配置的 SSH 别名为 `everything-web` 和 `everything-mcp`。二者分别使用独立设备密钥。其他设备需要单独授权，配置文件本身没有访问能力。不要向 Agent 提供管理员密钥。
- [Everything.cmd](../Everything.cmd) 仍打开本地演示库。Windows 的 `CheckGo.cmd` 查询本机凭据，不能证明服务器保存的凭据仍有效。

## 服务与边界

| 组件 | 实际配置 |
|---|---|
| `everything.service` | 开机启动，8 秒后重启异常退出的进程。主循环每 20 秒通知 systemd，连续 120 秒无响应触发恢复。主服务最多使用 3 个 CPU 核心、4 GiB 内存 |
| QQ 网关 | 主动向外建立 WebSocket，普通网络中断按退避策略重连。遇到平台明确拒绝身份或权限时会停止重试，需排查凭据或平台设置 |
| 主聊 | OpenCode Go 的 Hy4.1 Flash 接收主动对话、近期上下文和命中记录。账号限额、服务停机和网络中断都可能影响回复 |
| 摘要与索引 | 同机 llama.cpp b13721 加载 Qwen3-1.7B Q8_0，3 个 CPU 线程。BGE-small-zh-v1.5 生成 512 维向量。只根据用户发言自动提炼，寒暄可能跳过。失败可在网页重试 |
| 网页 | 服务器私有套接字 `/run/everything-ui/web.sock`。Windows 通过 SSH 仅监听 `127.0.0.1:18428`。本机应用可以访问这个回环地址 |
| `everything-mcp.socket` | 每个 SSH 会话按需启动 `everything-mcp@.service`，最多 3 个同时连接。只开放 `memory_search`、`memory_get`、`memory_review` 和 `memory_answer`。没有聊天凭据，不需网页隧道 |
| 数据 | 个人库目录权限 0700，数据库权限 0600。SQLite 本身未加密，管理员可访问。服务没有向公网开放网页、模型或 MCP 端口 |

Windows 保留了迁移时的原库和 `data/before-vps-*.sqlite3` 快照。之后的变化只写服务器。切勿为了重连而移除 `data/server.json`，否则可能启动旧库和第二个机器人。

## 管理员检查

在服务器上执行以下命令。输出只包括服务、心跳和库的统计信息。

```sh
systemctl is-enabled everything-ha-primary.service everything-replica.service
systemctl is-active everything.service everything-mcp.socket
systemctl show everything.service -p WatchdogTimestamp -p NRestarts -p MemoryCurrent
curl -fsS --unix-socket /run/everything-ui/web.sock http://127.0.0.1:18428/api/status |
  python3 -c 'import json,sys; s=json.load(sys.stdin); print(s["qq"]["state"],s["qq"]["gateway_counts"],s["chat"]["summary_ready"],s["count"])'
runuser -u everything -- python3 /opt/everything/tools/snapshot_db.py --check /var/lib/everything/personal.sqlite3
```

观察两次 `heartbeat` 是否增加。网页连接失败时先检查 `Personal.cmd` 和本机 SSH 配置。QQ 显示已连接但没有回复时，检查 `C2C_MESSAGE_CREATE` 是否变化、最近收发时间及 Go 的可用额度。一般不需要重启。确需重启时，确认没有待回复私聊，再执行 `systemctl restart everything.service`。

## 更换凭据

`/etc/everything/go.cred` 和 `/etc/everything/qq.cred` 使用 systemd 的本机密钥加密，启动时分别作为 `go.key`、`qq.json` 注入主服务。更新 Windows DSH 或本机 DPAPI 后，服务器凭据不会自动变化。迁移主机时应在新机重新加密。不要将原始凭据放进 Git、命令参数、日志或聊天记录。

管理员可在服务器的私密交互式终端运行下列程序，仅轮换选择的那项凭据。使用无回显输入，先生成新密文再原子替换。应提前确认新凭据有效，替换后重启主服务并复查状态。

```sh
cd /opt/everything
.venv/bin/python -B -m deploy.rotate
```

## 备份与恢复

主机故障时使用 [HAStatus.cmd](../HAStatus.cmd) 查看自动接管状态。请勿手动并行启动两套机器人。历史备份演练请用 [TestRecovery.cmd](../TestRecovery.cmd)，详见[整套恢复手册](./RECOVERY.md)。

异地加密备份由 `everything-backup.timer` 在北京时间每天 04:00 触发。运行 [RestoreCheck.cmd](../RestoreCheck.cmd) 即可隔离验证最新备份。密钥保管、指定日期和实际回滚步骤见[备份手册](./BACKUP.md)。以下命令供管理员额外创建本机单文件明文快照，目标文件必须不存在。

```sh
install -d -m 0700 -o everything -g everything /var/lib/everything/backups
runuser -u everything -- python3 /opt/everything/tools/snapshot_db.py /var/lib/everything/personal.sqlite3 "/var/lib/everything/backups/personal-$(date -u +%Y%m%dT%H%M%SZ).sqlite3"
```

恢复时先关掉写入端和所有已连接的 MCP 客户端，停止 `everything.service`、`everything-mcp.socket`，确认没有遗留的 `everything-mcp@*.service`。留存当前库及同名 WAL、SHM，再用 `tools/snapshot_db.py --check` 核对待恢复文件。使用干净路径恢复文件，将属主和权限还原为 `everything:everything` 和 `0600`，启动两项服务并复查。一次只允许一个机器人连接。

如果要回迁 Windows，先停用远端开机启动并传回最新的完整快照。核对后归档电脑旧库及其附属文件，用新快照恢复 `data/personal.sqlite3`，还原 `data/local-codex-before-vps.toml` 至 `.codex/config.toml`，最后移走 `data/server.json`，再启动本机个人库。
