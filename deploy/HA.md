# Everything 双机运行手册

原主机 `192.0.2.71` 负责 QQ、网页、只读 MCP 和后台摘要。备机 `198.51.100.72` 持续接收数据库副本，满足接管条件后才启动这些服务。Windows 上的辅助仲裁进程只交换心跳和会话标识，不接收聊天内容或数据库副本。**两台服务器互通时，电脑关机后自动退回双机保护。**

## 先检查状态

双击 [HAStatus.cmd](../HAStatus.cmd) 查看两端许可、最近一次复制确认、快照是否一致，以及 QQ、MCP、摘要和备份定时器的状态。一次不一致可能正好遇到新提交，隔几秒复查。在项目根目录中也可以用 PowerShell 查看机器可读结果。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m deploy.ha_status --json
```

| `witness` | 当前状态 | 需要做什么 |
| --- | --- | --- |
| `dual` | 双机直接续约，电脑未参与 | `ok=true` 时可以保持电脑关机 |
| `online` | 两台服务器已接受同一次电脑会话，主机仍直接向备机续约 | 适合日常运行。计划停用电脑时按下节操作 |
| `assisting` | 主机正依靠电脑的心跳维持运行 | **保持电脑和主机在线**，优先修复备机或两机间的网络，并检查复制 |
| `transition` | 两端还未确认同一状态 | 等待重新协商。主机已失联时让这台电脑联网并运行仲裁程序 |
| `promoted` | 备机已经接管 | 以备机数据为准，保持旧主机隔离，重建异地保护 |
| `unknown` | 无法确认当前保护状态 | 检查管理连接、守护单元和复制状态，不要据此强行启动另一台机器 |

同时看 `ok`、`same_snapshot` 和各节点详情。`ok=false` 时 QQ 仍可能在线。`promoted` 阶段即使 `ok=true` 也只表示接管后的服务检查通过，双机冗余仍待重建。状态检查使用单独的管理身份，SSH 查询失败本身不能证明服务器已停机。

## 电脑端管理

双击 [Witness.cmd](../Witness.cmd) 可查看本机心跳，选 `1` 启动或恢复，选 `2` 暂停，选 `3` 退出菜单。关闭菜单不会关闭后台进程。下面三条命令可按需单独运行。

```powershell
.\.venv\Scripts\python.exe -IB -X utf8 deploy\ha_companion.py status
.\Witness.cmd stop
.\Witness.cmd start
```

- **暂停或关机前**，先确认主机直接向备机续约，`ok=true` 且两端快照一致。若要确认已安全退回双机，先执行 `.\Witness.cmd stop`，等 `HAStatus.cmd` 显示“双机保护。”或 JSON 中 `witness` 变为 `dual` 后再关机。服务器会在最后一次有效心跳过期后通过直接协商撤回电脑授权，通常需要十几至二十几秒。暂停命令只等待电脑进程退出，不等待两端完成协商。
- **日常关机或休眠**无需先暂停。两台服务器互通时会自行退回双机，QQ、复制和每日备份继续运行。重新登录或唤醒后，电脑会尝试重新连接。手动暂停会保留在 `%LOCALAPPDATA%\EverythingMemory\witness\paused`，下次登录仍暂停，执行 `.\Witness.cmd start` 才恢复。
- **启动后**先看电脑端两条心跳，再用 `HAStatus.cmd` 确认 `online`。心跳正常只能说明最近与对应端点完成过交换。若只有一端可达，不能新建辅助授权。网页通过 [Personal.cmd](../Personal.cmd) 打开，关闭网页不影响后台仲裁。

## 故障与接管时间

| 情形 | 系统行为 |
| --- | --- |
| 双机模式下主机宕机 | 备机从最后一次直接授权起至少等待 **70 秒**，再核验快照与预装环境 |
| 电脑已参与，主机宕机，电脑仍能联系备机 | 电脑从最后一次确认主机健康起等 **18 秒**，撤销旧会话。备机确认撤销后重新等待完整的 **70 秒**，合计约 **88 秒** |
| 备机失联或两机之间的网络中断 | 已获辅助授权的健康主机能凭同一次电脑会话继续运行。若没有有效辅助授权，主机在原许可到期前停写。双机模式下，仍可用的备机会按安全窗口判断是否接管 |
| 电脑与主机在退回双机前一起失联 | 备机无法判断旧主机能否继续写入。`standby.stage=assisted` 时会等待电脑明确撤销旧会话，或等待原主机恢复直接协商。此时没有固定接管时限 |
| 主机正在依靠电脑续约，电脑又关机、断网过久或重启仲裁程序 | 旧会话不能继续续约，主机将停写。优先恢复主备互通。仅靠新电脑会话无法冷启动主机或恢复已过期的许可 |

70 秒和 88 秒描述安全等待时间。隔离测试覆盖了两种接管路径、主机依靠电脑持续续约、恢复直接续约及拒绝旧请求。测试没有切断生产服务器电源。心跳间隔、传输延迟、守护进程重启、磁盘检查、模型启动和 QQ 登录都会影响实际恢复时间。备机重启后会重新计算安全窗口，并保留原来的委托记录，直到按协议撤回。

### 失联后的检查顺序

1. 运行 [HAStatus.cmd](../HAStatus.cmd)。若是 `assisting`，不要重启主机、电脑或仲裁程序。恢复备机或网络后，确认重新直接续约、复制有新确认、两端快照一致。若备机正在等待旧会话撤销，让原电脑联网并确认未暂停。
2. 网页管理器会尝试重连。必要时重新打开 [Personal.cmd](../Personal.cmd)。原来的 MCP 会话请在 Agent 中重连。已复制旧版固定 SSH 配置的外部 Agent，请从[配置页面](http://127.0.0.1:18428/#mcp)更新为双机启动器。系统不会自动重发断开时的操作或 QQ 消息。
3. 用 [QQ 状态面板](http://127.0.0.1:18428/#qq) 核对网关，再发一条普通私聊验证收发。若已接管，旧主机恢复联网也不会自动回切。保留旧机库和两侧归档，核对可能未复制的临近故障记录，不要用旧机库覆盖新主机。
4. 接管后的历史备份暂存在备机本地。尽快用接管后的最新数据重建另一台备机，重新签发机器间专用密钥、核对访问控制和同步状态。新一轮双机关系需单独部署，当前没有自动反向复制、回切或跨库合并。
5. 两台都在线仍无服务时，检查下方守护单元和日志。不要删除租约文件或接管标志、跳过许可检查或强启旧机。只有核实对端已彻底隔离后才可手工重建。

## 登录自启与重新安装

当前 Windows 用户的启动目录 `shell:startup` 中有快捷方式 `Everything Memory Witness.lnk`。它在该用户登录时运行，在登录前不参与仲裁。若快捷方式缺失，按 `Win+R`，输入 `shell:startup`，在打开的目录中新建或修复快捷方式。

| 属性 | 值 |
| --- | --- |
| 目标 | `"C:\Dev\everything-memory\.venv\Scripts\pythonw.exe" -IB "C:\Dev\everything-memory\deploy\ha_companion.py" run` |
| 起始位置 | `C:\Dev\everything-memory` |
| 快捷方式名称 | `Everything Memory Witness.lnk` |

`run` 会保留手动暂停状态，`start` 会取消暂停。程序通过 Windows 命名互斥量限制同一台电脑只运行一份。重装 Windows 后先恢复项目和虚拟环境，并确认系统的 OpenSSH 客户端可用。项目移位后需同时修正解释器、脚本和起始目录。若只恢复 Windows 启动项且原密钥和服务器仍在，恢复快捷方式后直接启动并检查状态即可。

### 受限账号和凭据

- 电脑以 `everything-witness` 身份主动连接两台机器已有的 SSH 端口，严格检查主机指纹。Windows 专用私钥位于 `%USERPROFILE%\.ssh\id_ed25519_everything_witness`。限制私钥的读取权限，只授权这一台电脑，不要复制私钥到其他设备并行运行，也不要把凭据放入聊天、知识库或项目目录。
- 两端公钥都绑定 `restrict` 和固定命令。端点仅接受 `vote`，处理挑战、心跳和指定旧会话的撤销。这个密钥不能打开交互式 shell、建立端口转发、读取记忆库或控制服务。程序不需要管理员凭据来日常值守。该凭据影响服务可用性，仍须妥善保管。
- 重装系统后应先从可信渠道核对两台服务器的 SSH 主机指纹。旧电脑或私钥遗失时，先隔离旧设备，确认双机已接管续约或已完成安全恢复，再由管理员撤销两端旧授权，使用新的专用 Ed25519 密钥重新登记。不要通过关闭指纹校验来处理连接错误。

### 服务器端重装

以下操作仅供管理员在已配置高可用守护单元的 Debian 服务器上恢复受限心跳入口。仅更新快捷方式无需重装服务器。先检查角色、原有授权和备份，确认 `/opt/everything-ha/ha_vote.py`、`ha_witness_install.py` 与当前协议配套，由 root 持有，目录和文件均禁止组及其他用户写入。

把同一把电脑**公钥**的前两个字段单独放到各服务器的 `/root/everything-witness.pub`，一行只含 `ssh-ed25519` 和公钥正文，不带注释或选项。分别在对应节点以 root 运行本机那一条命令。

```sh
# 仅在原主机运行
/usr/bin/python3 -IB /opt/everything-ha/ha_witness_install.py primary < /root/everything-witness.pub

# 仅在备机运行
/usr/bin/python3 -IB /opt/everything-ha/ha_witness_install.py standby < /root/everything-witness.pub
```

安装器核对公钥格式和角色单元，建立专用系统账号、由 root 管理的登录目录 `/var/lib/everything-witness-login` 及其中的 `.ssh/authorized_keys`，并通过 `/etc/tmpfiles.d/everything-witness.conf` 在启动时准备 `/run/everything-witness`。重复执行相同配置会复核现有文件，遇到不同密钥、角色或不安全的目录权限会停止。先核实冲突来源，轮换时应保留旧授权的审计记录并确保旧密钥已撤销。恢复后执行 `.\Witness.cmd start`，再检查两端状态。

若要从旧版双机协议升级，先部署备机，再核实旧主机续约和复制已恢复，随后升级主机，最后启用电脑。备机写入新版租约后，不能单独退回只支持旧版租约的程序。

## 正常运行

- 原主机承担 QQ 网关、OpenCode Go、Qwen、网页和只读 MCP。在同一个 SQLite 连接上每约 250 毫秒观察提交，变化后从在线库创建一致快照，按页压缩增量，走固定主机指纹的 SSH 连接。基线改变会重新全量同步。发送服务使用独立、受限的 SSH 身份。
- 备机校验快照摘要、外键、全文索引关联和任务状态，刷盘后原子发布，保留上一个有效版本。独立备机账户持有实时副本 `/var/lib/everything-ha/standby.sqlite3`。激活前备机不运行另一个 QQ 实例。系统凭据在备机使用本机密钥加密，备机管理员能够访问在线副本和运行凭据。两台机器上的实时 SQLite 文件都是受文件权限保护的明文。
- 正常情况下，QQ 在回复前、网页在返回写入结果前等待提交之后的复制确认，最长约 5 秒。未确认时 QQ 和网页会提示。**电脑只能辅助续约，不能补齐异地副本。** 若主机在复制恢复前损坏，尚未复制的新记忆可能丢失。摘要任务会在原有任务租期到期后重试。尚未提交、正在调用云模型或切换期间没有收到的消息也可能缺失。复制会传播误删除，请保留每日加密历史版本，按[备份手册](./BACKUP.md)保管解密钥匙。
- 主机约每 5 秒直接续约，许可最长 40 秒。电脑约每 3 秒交换心跳，两端只接受本次启动以来、距本机发起挑战不足 14 秒的有效心跳。辅助续约以主机发起挑战的时刻为起点，最多延长至该时刻后 30 秒，每次都需确认应用仍健康且原许可未失效。数据库提交前和 QQ 回复前还会再次检查许可。
- QQ 状态或应用健康检查连续异常约 120 秒时，若备机环境、快照和近期复制检查通过，备机会拒绝直接续约并按安全窗口处理。若复制中断而原主机仍能联系备机，系统会给原主机追平数据的机会。主机完全失联后仍按最后可用快照和安全窗口处理。
- 两机采用单写入节点，依赖操作系统能及时执行停服和时钟正常推进，没有云厂商强制断电能力。单次复制传输上限 128 MiB，库接近 100 MiB 时请核对全量包大小、耗时、磁盘和内存。备机资源较少，摘要采用 4096 token 上下文及量化缓存。

## 运维检查

主机与备机由各自的守护单元启动。主应用、定时器和 MCP socket 的独立开机启动已关闭，由守护单元按许可启动。不要手动启用双份服务。

```sh
# 原主机
systemctl status everything-ha-primary.service everything-replica.service
journalctl -u everything-ha-primary.service -u everything-replica.service -n 30 --no-pager
systemctl list-timers everything-backup.timer --no-pager
# 备机
systemctl status everything-ha-standby.service
journalctl -u everything-ha-standby.service -n 30 --no-pager
```

守护程序在 `/opt/everything-ha`，备机管理状态目录为 `/var/lib/everything-recovery`。备机用进程锁和启动时钟管理持久化租约。接管决定会持久化并拒绝旧主机续约、拒收旧主机复制包。备机核对未改动的预装数据库，随后替换数据库并写入 `ha-active`。已经有新写入时不会重复导入。手动恢复入口在双机管理下锁定。

[隔离演练](../TestRecovery.cmd) 可检验历史加密恢复点，建议在尚未接管且备机资源空闲时运行。更新程序、模型或轮换凭据时需要同步部署到两台机器并分别核验。每日归档不包含电脑仲裁私钥，也不会将程序升级或凭据轮换自动应用到待命实例。

技术参考见 [SQLite 在线备份](https://www.sqlite.org/backup.html)、[data_version](https://www.sqlite.org/pragma.html#pragma_data_version)、[systemd 单元依赖](https://www.freedesktop.org/software/systemd/man/latest/systemd.unit.html)、[OpenSSH 手册](https://man.openbsd.org/sshd.8) 和 [Windows CreateMutexW](https://learn.microsoft.com/en-us/windows/win32/api/synchapi/nf-synchapi-createmutexw)。
