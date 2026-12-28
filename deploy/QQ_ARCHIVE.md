# QQ 小号独立加密备份

[导出器](qq_archive.py)只生成独立的 age 密文。[服务单元](everything-qq-archive.service)不依赖 QQ 在线，不启动客户端，不发送消息。验包仅在内存校验，不写回文件，也不会执行包中的程序。

## 备份边界

| 内容 | 文件和权限 |
| --- | --- |
| 小号来源标识与固定账号 | `/var/lib/eqqbridge/key` 是 32 字节的来源密钥，`account` 是固定账号的 64 位十六进制摘要。目录为 `eqqbridge:eqqreceive 0700`，文件为 `0600` |
| 逐群分页进度 | 同目录 `history.json` 可缺省。只允许账号摘要、批次、各群摘要、状态、数字游标和计数。上限为 4,000,000 字节、3,000 个群 |
| 收发配置 | `/etc/everything-secondary` 为 `root:root 0711`。其下 `bridge.json` 为 `eqqbridge:root 0400`，`app.json` 为 `everything:root 0400`。校验共同的签名密钥、主号尾号和授权群数 |
| 程序文本 | `/opt/everything-qq/bridge` 下三个 Python 文件、`window` 下两个 Python 文件、`profile/plugins/everything_inbox` 下的清单与五个 CJS 文件，另加 `/etc/systemd/system` 下四个 QQ 服务和计时器文件。文件均为 `root:root 0644` |

来源密钥和收发签名密钥分别使用。普通应用只能读取原有的 `app.json` 及新生成的密文，不能借此读取来源密钥和完整群名单。签名配置包含个人标识，解密内容应按密钥管理。登录态、二维码、会话缓存、聊天正文、客户端二进制、插件宿主、运行时套接字和日志均不在清单内。原文、归纳、遗忘标记及收件规则仍依赖 SQLite 备份。

## 导出与接入

1. 导出程序预期放在 `/opt/everything-qq/archive/qq_archive.py`，目录和文件由 root 管理，禁止组和其他用户写入。服务以 `root:everything` 运行，只允许本地 Unix 套接字。固定读取 `/etc/everything-backup/recipient.txt`，要求 `root:everything 0640` 及单个现有 X25519 收件人。系统 `/usr/bin/age` 直接从管道读取明文。
2. 仅在装有小号的主机上，通过 `everything-backup.service` 的主机专用 drop-in 增加以下依赖。单独安装导出单元不会自动排程。辅助导出失败时应保留原有数据库备份，并将小号未覆盖单独报告。

   ```ini
   [Unit]
   Wants=everything-qq-archive.service
   After=everything-qq-archive.service
   ```
3. 每次导出先撤掉前次正常产物。父目录禁止符号链接，输入必须为单链接普通文件。程序只在 `/run/everything-qq-archive`（`root:everything 0750`）写入密文临时文件，同目录原子发布为 `secondary.age`（`root:everything 0640`）。标准输出和错误均关闭，退出码 0 表示成功。该目录位于运行时文件系统，重启后需重新导出。
4. 将同一版本的受信任代码安装到 `/opt/everything/deploy/qq_archive.py`，归 root 管理且不允许普通用户写。Linux 备份侧在 SQLite 快照**之前**调用 `deploy.qq_archive.read_fresh()`，把返回的 `(created, blob)` 缓存在本次进程中。缺少包时返回 `None`，陈旧、权限异常和外形错误抛出 `ArchiveError`。创建时间是 UTC Unix 整秒，取自文件修改时间，与密文内时间一致。拒收未来时间及超过 900 秒的文件，密文上限为 6 MiB。
5. 将创建秒数及密文一起纳入签名清单的可选字段。不要放入按普通权限展开的程序文件列表，不扩展原有的必需凭据集合。签名前要检查整个清单的 16 MiB 上限。旧备份没有该字段时，按原流程恢复核心功能，小号覆盖状态单列为缺失。

## Windows 内存验包

先验证外层签名及使用的备份批次，再调用以下接口。这里的 `unseal` 沿用 [Windows 恢复流程](dr_windows.py)中本机 age 解密函数，`blob` 与 `created` 来自已验签的清单。

```python
from deploy import qq_archive

qq_archive.validate_ciphertext(blob)
summary = qq_archive.validate_plaintext(unseal(blob), expected_created=created)
```

第一步只检查大小和单个 X25519 收件人的 age v1 头。完整性由 age 解密和外层验签保证。解密结果为规范化 UTF-8 JSON，格式名 `everything-qq-1`。键名为固定相对路径，程序以文本保存，二进制来源密钥转为小写十六进制，每项附所存文本的 SHA-256。拒绝重复字段、越界路径、额外文件、配置不一致、计数异常或损坏内容。只返回 `created`、`history` 和 `files`，有游标时 20 项，无游标时 19 项。演练不要发送或打印任何解密正文。

**恢复条件。** 必须先隔离旧实例，另行准备干净客户端并由本人扫码。保留原始来源密钥和固定账号才能继续匹配已有出处、暂停群和遗忘标记。账号固定摘要与历史账号摘要的生成规则不同，离线验包不能代替重新登录后的身份确认。游标只能与对应的数据库快照、账号和批次配合使用。捕获游标早于数据库快照时，少数页面可能重复读取，由现有去重机制处理。错配、游标丢失或新客户端找不到定位消息时，使用原来源密钥从最新消息重扫。不要把包中代码直接以 root 运行。

## 隔离验证

[TestRecovery.cmd](../TestRecovery.cmd) 会在 Windows 本机验证已签名的附加包，并在内存中比对数据库。结果为 `aligned` 表示批次和来源账号与快照相符，仍需确认登录后能找到旧消息。结果为 `rescan` 时，保留原来源密钥并重新扫描。`unchecked` 表示未完成核对，例如快照超过 128 MiB 或本机 SQLite 不支持内存反序列化。小号包缺失或损坏会单独提示，主系统仍能使用完整的数据库备份。演练环境不会收到小号的已解密配置。

`python -B -X utf8 -m pytest -q tests/test_qq_archive.py` 使用临时目录和合成文件验证权限、链接、异常输入、陈旧密文和失败清理。若机器有 age 和 age-keygen，还会用一次性身份测试加密、解密及损坏拒绝。Windows 用模拟的 Linux 属性执行权限分支。部署前仍需在隔离 Linux 环境验证 unit、目录属主、非特权读取和主备份独立降级。
