"""Read both HA controllers without opening the personal database or returning any content."""

import argparse
import json
import shlex
import subprocess
from concurrent.futures import ThreadPoolExecutor

from . import dr_windows

CHECK = """
import json,sys,os,time
sys.path.insert(0,'/opt/everything-ha')
import ha_host as h
role=sys.argv[1]
def active(unit):
 try:
  return h.call(['systemctl','is-active',unit]).strip()==b'active'
 except Exception:
  return False
report={'online':True,'guard':active('everything-ha-'+role+'.service'),'app':active('everything.service'),
        'mcp':active('everything-mcp.socket'),'backups':active('everything-backup.timer')}
if report['app']:
 try:
  s=json.loads(h.call(['curl','-fsS','--max-time','2','--unix-socket','/run/everything-ui/web.sock','http://127.0.0.1:18428/api/status']))
  report.update(qq=s['qq']['state']=='connected',summary=s['chat']['summary_ready'],chat=s['chat']['ready'])
 except Exception:
  pass
if role=='primary':
 report.update(leased=h.local_allowed(),sender=active('everything-replica.service'))
 if report['leased']:
  permit=json.loads(h.PERMIT.read_bytes())
  report.update(assisted=permit.get('assisted',False),via=permit.get('via','standby'))
 if h.ha_sender.ACK.is_file():
  a=json.loads(h.ha_sender.ACK.read_bytes())
  report.update(checked=round(h.now()-a['checked'],2),sha=a['sha'],last_mode=a['transfer'])
else:
 if h.ACTIVE.exists():
  report.update(promoted=True,armed=True)
 else:
  st=json.loads(h.WATCH.read_bytes())
  report.update(assisted=bool(st.get('assist')),witness_seen=st.get('witness_seen',False))
  report.update(promoted=False,armed=h.ARMED.is_file(),ready=st['app_ready'],fresh=st.get('fresh',False),
    valid=st['snapshot_ok'],check_age=int(time.time())-st['at'],sha=st.get('sha'),stage=st['stage'])
print(json.dumps(report))
"""


def node(role):
    host = dr_windows.PRIMARY if role == "primary" else dr_windows.STANDBY
    try:
        result = subprocess.run(
            [*dr_windows._admin(host), "/usr/bin/python3 -IB -c " + shlex.quote(CHECK) + " " + role],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
            timeout=15,
        )
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"online": False}


def report():
    with ThreadPoolExecutor(2) as pool:
        main, standby = pool.map(node, ["primary", "standby"])
    a, b = main.pop("sha", None), standby.pop("sha", None)
    same = bool(a and a == b)
    promoted = standby.get("promoted", False)
    live = standby if promoted else main
    running = all(live.get(k) for k in ("guard", "app", "mcp", "backups", "qq", "chat", "summary"))
    safe = (
        main.get("leased")
        and main.get("sender")
        and 0 <= main.get("checked", 999) < 8
        and standby.get("guard")
        and standby.get("armed")
        and standby.get("valid")
        and standby.get("ready")
        and standby.get("fresh")
        and 0 <= standby.get("check_age", 999) < 15
        and same
        and not standby.get("app")
        and standby.get("stage") == "leased"
    )
    if promoted:
        mode = "promoted"
    elif main.get("via") == "pc":
        mode = "assisting"
    elif main.get("assisted") and standby.get("assisted") and standby.get("witness_seen"):
        mode = "online"
    elif main.get("assisted") or standby.get("assisted"):
        mode = "transition"
    elif safe:
        mode = "dual"
    else:
        mode = "unknown"
    healthy = running and (not main.get("app") if promoted else safe and mode in ("dual", "online"))
    return {
        "primary": main,
        "standby": standby,
        "same_snapshot": same,
        "ok": bool(healthy),
        "witness": mode,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    info = report()
    if args.json:
        print(json.dumps(info))
    else:
        a, b = info["primary"], info["standby"]
        for title, values in (("原主机", a), ("备机", b)):
            if not values.get("online"):
                print(title, "无法获取状态")
            elif values.get("app"):
                print(title, "正在提供服务")
                for label, key in (
                    ("QQ", "qq"),
                    ("主模型配置", "chat"),
                    ("摘要", "summary"),
                    ("MCP", "mcp"),
                    ("备份定时器", "backups"),
                ):
                    print(" ", label, "正常" if values.get(key) else "待确认")
            elif values.get("stage") == "assisted":
                print(title, "等待电脑撤销旧会话，暂不能接管")
            elif (
                values.get("armed")
                and values.get("ready")
                and values.get("guard")
                and values.get("valid")
                and 0 <= values.get("check_age", 999) < 15
                and values.get("stage") == "leased"
                and info["witness"] in ("dual", "online")
            ):
                print(title, "已就绪，等待自动接管")
            else:
                print(title, "应用未启动")
        if b.get("promoted"):
            print("备机已接管。请保持旧主机隔离，重新建立异地备份。")
        elif info["witness"] == "assisting":
            print("电脑正在辅助主机续约。请保持电脑在线，尽快恢复双机通信并检查复制。")
        elif info["witness"] == "transition":
            print("正在核对电脑仲裁状态。若主机已失联，请保持或恢复电脑在线。")
        elif info["ok"]:
            print("双机保护，电脑辅助仲裁在线。" if info["witness"] == "online" else "双机保护。")
        if info["ok"] and not b.get("promoted"):
            print("自动接管已就绪。两端快照一致，最近确认距今", a["checked"], "秒。")
        if not info["ok"]:
            print("尚未确认全部正常。请稍后重试，并查看 deploy/HA.md。不要同时手动启动两台机器。")
    return 0 if info["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
