# 个人库异地备份与恢复

主机故障时请查看[双机自动接管](./HA.md)。此页描述数据库单独恢复和日常备份行为。持续复制使用备机独立状态目录。以下仅接收密文的限制专指历史归档目录。

在已安装小号导出器的主机上，每日系统包可附带[单独加密的小号程序、配置和分页断点](QQ_ARCHIVE.md)。附加包不含 QQ 客户端登录态。通过 [TestRecovery.cmd](../TestRecovery.cmd) 核对实际覆盖和账号、批次是否匹配。辅助导出失败时仍保留主系统备份，并报告小号包缺失。

## 先保管解密钥匙

本机的 `%USERPROFILE%\.ssh\everything-recovery\identity.txt` 是 age 解密私钥。只允许当前 Windows 账户和 SYSTEM 访问。**请将这个文件单独复制到受保护的离线加密介质。** 文件本身没有口令，拿到它和备份文件即可解密。两台服务器都没有这把私钥，若本机和离线副本都丢失，旧密文将无法恢复。

同目录的 `id_ed25519_vault` 只用于通过 SSH 下载密文，和解密私钥用途不同。换电脑时可以重新授权新的下载密钥。不要把私钥放进聊天、Git、知识库或备份机。

## 每天发生什么

1. 主机的 `everything-backup.timer` 按北京时间每天 04:00 触发，电脑可以关机。错过时间后会在主机恢复、计时器启动时补一次。失败后每隔 15 分钟重试，8 小时内最多尝试 4 次。
2. 发送端使用 SQLite 在线备份 API 为 `/var/lib/everything/personal.sqlite3` 创建一致快照，检查完整性、外键、全文索引和摘要任务。快照涵盖 QQ 与网页聊天、会话关联、摘要、记忆、反馈、修订历史、向量及全文索引。模型和程序另存为运行包与系统包。系统包把本轮快照、运行包、服务配置以及二次加密的 QQ 和 Go 凭据绑定到同一签名清单。
3. 主机在私有运行目录使用 [age](https://github.com/FiloSottile/age) 与本机生成的 X25519 公钥加密，先移除快照明文，再经固定主机密钥的 SSH 通道上传。备份机只接收密文，目录为 `/var/lib/everything-vault/incoming`。收件端校验长度和 SHA-256，确认写入后才发布，历史文件不覆盖。
4. 历史归档接收端只接受主机专用上传密钥的写入请求。Windows 使用独立只读密钥查询和下载。备机接管后自动启用本地加密备份。
5. 目前保留所有成功备份，旧快照可能包含后来从在线库删除的记录。为备份机保留 2 GiB 空间。数据库、系统包和运行包的密文接收上限分别为 1 GiB、512 MiB 和 4 GiB。主机临时空间及备份任务的 384 MiB 内存上限会先限制大库。库达到约 100 MiB 时建议复查空间和限额。没有配置外部消息告警。

## 隔离验证

双击 [RestoreCheck.cmd](../RestoreCheck.cmd)。它会从备份机下载最新密文，核对文件摘要，在本机受限目录中解密，再用独立副本校验数据库、QQ 对话、摘要原话、BGE 向量、全文索引和只读 MCP。操作完成后清理临时文件。此流程不会启动另一个机器人、请求 Go 或覆盖在线数据。

手动使用时，在项目根目录执行以下 PowerShell 命令。文件名使用 UTC 时间。若需要核对主机当时生成的明文摘要，可从主机日志取得对应回执中的 `snapshot_sha256`。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m deploy.restore_backup --list
.\.venv\Scripts\python.exe -B -X utf8 -m deploy.restore_backup --summary
.\.venv\Scripts\python.exe -B -X utf8 -m deploy.restore_backup --name "<完整密文文件名>" --expected-sha256 "<快照摘要>"
```

错误 `ssh` 表示需检查网络、备份机和 SSH 配置中的 `everything-backups`。错误 `identity` 或 `decrypt` 时检查本机私钥，以及 `%LOCALAPPDATA%\EverythingMemory\age-v1.4.0\age.exe`。遇到 `ciphertext`、`snapshot_digest` 或 `validation` 时保留故障文件，改验更早的备份并核对回执。

## 真正恢复数据时

1. 先验证所选日期。确认后在同一条命令末尾增加 `--keep`，会在本机 `everything-recovery` 目录保留一份已经验证的 `restored-*.sqlite3` 明文。不会覆盖已有文件。
2. 通过受信的管理员 SSH 通道，将该文件传至主机受限的独立暂存路径。核对 SHA-256 和 `tools/snapshot_db.py --check` 的结果。
3. 只有决定替换在线库时才需要停机。先停止备份计时器，等待正在运行的备份结束。断开 MCP 客户端，停止 `everything-mcp.socket` 与 `everything.service`，确认没有活动的 `everything-mcp@*.service`。保存当前库、同名 WAL 和 SHM，以便回退。
4. 确保目标路径没有旧 WAL、SHM 或同名残留文件，再把验证过的快照安装为 `/var/lib/everything/personal.sqlite3`，属主为 `everything:everything`，权限为 `0600`。恢复期间产生的新消息不会自动合并，切换前要确认所选时间。
5. 启动主服务、MCP 套接字和备份计时器。按[运维手册](./README.md)核对 QQ 心跳、模型状态和记忆数量。确认数据无误后妥善处理临时明文。

## 主机管理员巡检

```sh
systemctl is-enabled everything-backup.timer
systemctl list-timers --no-pager everything-backup.timer
systemctl show everything-backup.service -p Result -p ExecMainStatus -p NRestarts
journalctl -u everything-backup.service --since '2 days ago' -o cat --no-pager
```

备份是一次性任务，成功完成后服务显示 inactive 属正常情况。计时器应为 active，日志应有数据库和系统包两份成功回执。只有数据库回执时，该轮整套备份尚未完成。手动运行 `systemctl start everything-backup.service` 会新增一个恢复点。

发送端的 SSH 配置、主机指纹、加密的上传密钥与收件公钥位于 `/etc/everything-backup/`。收件端的两个固定命令位于 `/opt/everything-vault/`，对应授权文件为 `/var/lib/everything-vault/.ssh/authorized_keys`。主机出口 IP 变化时，应核对上传密钥的来源限制。
