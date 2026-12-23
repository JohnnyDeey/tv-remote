import asyncio
import re
import json
import subprocess
import websockets
import socket

PORT = 8765
launched_apps = []
ADB = ["/data/data/com.termux/files/usr/bin/adb", "-s", "localhost:5555", "shell"]

import socket as _gs
_gt = _gs.socket()
_gt.settimeout(0.5)
if _gt.connect_ex(("127.0.0.1", 8765)) == 0:
    raise SystemExit(0)
_gt.close()

SKIP_PKGS = {"com.android.systemui", "com.android.tv.settings", "com.termux", "com.control.device"}

def _resolve_alive(p, alive):
    q = p
    while q.count('.') >= 2:
        if q in alive:
            return q
        q = q.rsplit('.', 1)[0]
    return p

def real_running_apps():
    # apps with a live task on the decoder, most recent first
    try:
        out = subprocess.run(ADB + ["dumpsys", "activity", "recents"], capture_output=True, text=True, timeout=8).stdout
        alive = set(p.split(":")[0] for p in subprocess.run(ADB + ["ps", "-A", "-o", "NAME"], capture_output=True, text=True, timeout=8).stdout.split())
    except Exception:
        return launched_apps
    apps = []
    for m in re.finditer(r"Recent #\d+: Task\{[^}]*?type=standard A=\d+:([\w.]+)", out):
        pkg = _resolve_alive(m.group(1), alive)
        if not pkg.startswith(tuple(SKIP_PKGS)) and pkg not in apps and pkg in alive:
            apps.append(pkg)
    return apps

def foreground_pkg():
    # package of the app currently in front, or None
    try:
        out = subprocess.run(ADB + ["dumpsys", "activity", "activities"], capture_output=True, text=True, timeout=8).stdout
    except Exception:
        return None
    m = re.search(r"ResumedActivity: ActivityRecord\{\S+ u\d+ ([\w.]+)/", out)
    return m.group(1) if m else None

def reconnect_adb():
    try:
        subprocess.run(["/data/data/com.termux/files/usr/bin/adb", "connect", "localhost:5555"], timeout=5)
    except:
        pass

import os, threading
HOME_DIR = "/data/data/com.termux/files/home"
LABELS_FILE = HOME_DIR + "/app_labels.json"
AAPT = "/data/data/com.termux/files/usr/bin/aapt"
ADBBIN = "/data/data/com.termux/files/usr/bin/adb"
_LB = {"busy": False}

def load_labels():
    try:
        with open(LABELS_FILE) as f:
            return json.load(f)
    except Exception:
        return {}

def label_for(pkg):
    tmp = HOME_DIR + "/_l.apk"
    try:
        out = subprocess.run(ADB + ["pm", "path", pkg], capture_output=True, text=True, timeout=8).stdout
        paths = [l[8:].strip() for l in out.splitlines() if l.startswith("package:")]
        if not paths:
            return None
        base = next((p for p in paths if p.endswith("base.apk")), paths[0])
        subprocess.run([ADBBIN, "-s", "localhost:5555", "pull", base, tmp], capture_output=True, timeout=60)
        o = subprocess.run([AAPT, "dump", "badging", tmp], capture_output=True, text=True, timeout=20).stdout
        m = re.search(r"application-label:'([^']*)'", o) or re.search(r"launchable-activity:[^\n]*label='([^']*)'", o)
        return m.group(1) if m and m.group(1) else None
    except Exception:
        return None
    finally:
        try:
            os.remove(tmp)
        except Exception:
            pass

SHELL_ALLOW = [
    r"dumpsys meminfo \| sed -n '/Total PSS by process:/,/Total PSS by OOM adjustment:/p'",
    r"dumpsys activity activities \| grep ResumedActivity",
    r"head -3 /proc/meminfo",
    r"cat /sdcard/app_meta\.json 2>/dev/null",
    r"am force-stop [A-Za-z0-9_.]+",
    r"cmd wifi set-wifi-enabled (enabled|disabled)",
    r"cmd wifi set-scan-always-available (enabled|disabled)",
    r"cmd wifi status \| head -n 2",
]

async def handler(websocket):
    async for message in websocket:
        try:
            data = json.loads(message)
            action = data.get("action")

            if action == "text":
                text = data.get("text", "")
                # Map special characters to their escaped versions for ADB
                special = {
                    '#': '\\#',
                    '&': '\\&',
                    '*': '\\*',
                    '(': '\\(',
                    ')': '\\)',
                    '?': '\\?',
                    '<': '\\<',
                    '>': '\\>',
                    '|': '\\|',
                    '"': '\\"',
                    "'": "\\'",
                    '!': '\\!',
                    ';': '\\;',
                    '`': '\\`',
                    '$': '\\$',
                    '\\': '\\\\',
                }
                result = ''
                for ch in text:
                    result += special.get(ch, ch)
                result = result.replace(' ', '%s')
                subprocess.run(ADB + ["input", "text", result])

            elif action == "key":
                keycode = data.get("keycode", 0)
                subprocess.run(ADB + ["input", "keyevent", str(keycode)])

            elif action == "ping_tv":
                import subprocess as sp
                result = sp.run(["ping", "-c", "1", "-W", "1", "192.168.68.109"], capture_output=True)
                reachable = result.returncode == 0
                await websocket.send(json.dumps({"status": "ok", "reachable": reachable}))
                continue

            elif action == "hide_keyboard":
                subprocess.run(ADB + ["input", "keyevent", "111"])
                await websocket.send(json.dumps({"status": "ok"}))
                continue

            elif action == "get_apps":
                result = subprocess.run(
                    ADB + ["cmd", "package", "list", "packages", "-3"],
                    capture_output=True, text=True
                )
                packages = [line.replace("package:", "").strip()
                        for line in result.stdout.strip().split("\n")
                        if line.startswith("package:")]
                await websocket.send(json.dumps({"status": "ok", "apps": packages}))
                continue

            elif action == "launch_app":
                package = data.get("package", "")
                (lambda r: r if "No activities found" not in ((r.stdout or "") + (r.stderr or "")) else subprocess.run(ADB + ["monkey", "-p", package, "-c", "android.intent.category.LEANBACK_LAUNCHER", "1"], capture_output=True, text=True))(subprocess.run(ADB + ["monkey", "-p", package, "-c", "android.intent.category.LAUNCHER", "1"], capture_output=True, text=True))
                if package and package not in launched_apps:
                    launched_apps.append(package)

            elif action == "save_app_meta":
                pkg = data.get("package", "")
                name = data.get("name", "")
                color = data.get("color", "")
                try:
                    with open("/sdcard/app_meta.json", "r") as f:
                        meta = json.load(f)
                except:
                    meta = {}
                if pkg:
                    meta[pkg] = {"name": name, "color": color}
                with open("/sdcard/app_meta.json", "w") as f:
                    json.dump(meta, f)

            elif action == "get_app_meta":
                try:
                    with open("/sdcard/app_meta.json", "r") as f:
                        meta = json.load(f)
                except:
                    meta = {}
                await websocket.send(json.dumps({"status": "ok", "meta": meta}))
                continue

            elif action == "wol":
                import socket
                mac = "74:24:ca:d7:c6:03"
                mac_bytes = bytes.fromhex(mac.replace(":", ""))
                magic = b'\xff' * 6 + mac_bytes * 16
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.sendto(magic, ('255.255.255.255', 9))
                sock.sendto(magic, ('192.168.68.255', 9))
                sock.sendto(magic, ('192.168.1.255', 9))
                sock.close()

            elif action == "find_tv":
                warm_arp(websocket.local_address[0])
                await asyncio.sleep(2)
                ip = find_tv_ip()
                await websocket.send(json.dumps({"status": "ok", "ip": ip}))
                continue

            elif action == "get_running_apps":
                await websocket.send(json.dumps({"status": "ok", "running_apps": await asyncio.to_thread(real_running_apps)}))
                continue

            elif action == "exit_app":
                pkg = data.get("package", "")
                # press Back only while this app is in front; stop as soon as it has closed
                for i in range(5):
                    if foreground_pkg() != pkg:
                        if i == 0:  # not in front: nothing to press Back on, so stop it
                            subprocess.run(ADB + ["am", "force-stop", pkg])
                        break
                    subprocess.run(ADB + ["input", "keyevent", "4"])
                    await asyncio.sleep(0.7)
                if pkg in launched_apps:
                    launched_apps.remove(pkg)

            elif action == "kill_app":
                pkg = data.get("package", "")
                subprocess.run(ADB + ["am", "force-stop", pkg])
                if pkg in launched_apps:
                    launched_apps.remove(pkg)

            elif action == "shell":
                cmd = data.get("command", "")
                if not any(re.fullmatch(pat, cmd) for pat in SHELL_ALLOW):
                    await websocket.send(json.dumps({"status": "error", "msg": "command not allowed", "id": data.get("id")}))
                    continue
                r = await asyncio.to_thread(subprocess.run, ADB + [cmd], capture_output=True, text=True, timeout=20)
                await websocket.send(json.dumps({"status": "ok", "id": data.get("id"), "output": r.stdout}))
                continue

            elif action == "get_app_labels":
                pk = data.get("packages") or [l.replace("package:", "").strip() for l in subprocess.run(ADB + ["cmd", "package", "list", "packages", "-3"], capture_output=True, text=True).stdout.splitlines() if l.startswith("package:")]
                labels = load_labels()
                missing = [p for p in pk if p not in labels]
                if missing and not _LB["busy"]:
                    _LB["busy"] = True
                    def work(lst):
                        try:
                            cur = load_labels()
                            for p in lst:
                                cur[p] = label_for(p) or p
                                with open(LABELS_FILE, "w") as f:
                                    json.dump(cur, f)
                        finally:
                            _LB["busy"] = False
                    threading.Thread(target=work, args=(missing,), daemon=True).start()
                await websocket.send(json.dumps({"status": "ok", "labels": labels, "pending": len(missing)}))
                continue

            elif action == "longpress":
                keycode = data.get("keycode", 0)
                subprocess.run(ADB + ["input", "keyevent", "--longpress", str(keycode)])

            await websocket.send(json.dumps({"status": "ok"}))

        except Exception as e:
            try:
                await websocket.send(json.dumps({"status": "error", "msg": str(e)}))
            except:
                pass

TV_MAC = "74:24:ca:d7:c6:03"

def warm_arp(local_ip):
    # send a tiny packet to every address on our subnet so the decoder
    # learns which devices are there (fills the 'ip neigh' table)
    prefix = local_ip.rsplit('.', 1)[0]
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setblocking(False)
    for i in range(1, 255):
        try:
            s.sendto(b'x', (f"{prefix}.{i}", 9))
        except Exception:
            pass
    s.close()

def find_tv_ip():
    try:
        result = subprocess.run(
            ['/data/data/com.termux/files/usr/bin/adb', '-s', 'localhost:5555', 'shell', 'ip neigh'],
            capture_output=True, text=True
        )
        for line in result.stdout.splitlines():
            if TV_MAC in line.lower():
                return line.split()[0]
    except:
        pass
    return None

async def keep_wss_alive():
    pass  # Removed — phone handles TV connection directly

async def keep_adb_alive():
    while True:
        try:
            result = subprocess.run(ADB + ["echo", "ok"], capture_output=True, text=True, timeout=5)
            if "ok" not in result.stdout:
                reconnect_adb()
        except:
            reconnect_adb()
        await asyncio.sleep(30)

def _port_open(port):
    s = socket.socket()
    s.settimeout(0.5)
    try:
        s.connect(("127.0.0.1", port))
        return True
    except Exception:
        return False
    finally:
        s.close()


def _channels_loop():
    # decoder only: runs /sdcard/channels.py and restarts it when it stops or the file changes
    import sys, time, hashlib
    path = "/sdcard/channels.py"
    try:
        subprocess.run(["pkill", "-f", path], capture_output=True)
    except Exception:
        pass
    time.sleep(1)
    child = None
    last = None
    while True:
        try:
            if os.path.exists(path):
                with open(path, "rb") as fh:
                    h = hashlib.md5(fh.read()).hexdigest()
                if child is not None and (h != last or child.poll() is not None):
                    if child.poll() is None:
                        child.terminate()
                        try:
                            child.wait(5)
                        except Exception:
                            pass
                    child = None
                if child is None and not _port_open(8766):
                    child = subprocess.Popen([sys.executable, path], stdout=open("/sdcard/channels.log", "a"), stderr=subprocess.STDOUT)
                    last = h
        except Exception:
            pass
        time.sleep(10)


threading.Thread(target=_channels_loop, daemon=True).start()


async def main():
    async with websockets.serve(handler, "0.0.0.0", PORT):
        asyncio.create_task(keep_adb_alive())
        await asyncio.Future()

asyncio.run(main())