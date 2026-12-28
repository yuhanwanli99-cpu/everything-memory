"""Synthetic examples for an isolated demo. Never seed an arbitrary user's database."""

import sqlite3
from contextlib import closing

EXAMPLES = [
    "每晚多做一小时，真的能提高项目完成率吗？",
    "每晚多做一小时，肯定没用吧？",
    "我现在有几台服务器？",
    "我的笔记本显存到底多大？",
    "我为什么决定先做 QQ 入口？",
    "总结我最近的记忆",
]


def populate_once(memory, path):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS sample_install (version INTEGER PRIMARY KEY)")
        if db.execute("SELECT 1 FROM sample_install").fetchone():
            return
        seed(memory)
        db.execute("INSERT INTO sample_install VALUES(1)")


def seed(memory):
    def add(key, text, kind, source, actor="owner"):
        return memory.capture(text, kind, actor, source, "example/" + key)

    add(
        "priority",
        "我决定先做 QQ 入口，因为手机和电脑都能接着聊，平时也不用额外打开笔记软件。",
        "decision",
        "项目复盘",
    )
    add("agent", "可以考虑在开发机上添置一块更大显存的显卡。", "note", "助手建议", "agent")
    add("friend", "我刚给笔记本换了 32 GB 内存。", "note", "群友发言", "other")
    add("plan", "8 核 8 GB 云服务器只是备选方案，还没有购买。先观察高峰时段的负载。", "plan", "扩容备忘")
    add(
        "hosts",
        "目前在用的云服务器共有 2 台，一台 4 核 8 GB，另一台 2 核 4 GB。",
        "fact",
        "设备清单",
        "tool",
    )
    laptop = add("laptop", "我的笔记本有 24 GB 显存。", "fact", "设备笔记")
    if laptop["version"] == 1:
        memory.revise(
            laptop["id"],
            "我的拯救者笔记本配备 RTX 5060，显存 8 GB，系统内存 24 GB。",
            reason="更正口误，之前把系统内存当作显存。",
            expected_version=1,
        )

    claim = add("extra-hour", "每晚多做一小时，能提高项目的按时完成率。", "hypothesis", "个人假设")
    observations = [
        ("supports", "周二多做了一小时，原计划延期的检索测试当晚就完成了。", "周二复盘"),
        ("contradicts", "另外三晚也多做了一小时，三项任务都没能按时完成。", "本周任务记录"),
        ("uncertain", "没有记录平常工作时长下的完成率，也没有标注任务难度。", "复盘备注"),
    ]
    for relation, text, source in observations:
        memory.outcome(claim["id"], text, relation, source, "owner", "example/" + relation)
