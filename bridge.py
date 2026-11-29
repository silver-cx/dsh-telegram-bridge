#!/usr/bin/env python3
"""Telegram -> DeepSeek Harness 桥接（原型）。

手机把视频链接发给自己的 Telegram bot，这台电脑（macOS 或 Windows）上的本脚本收到后，
用 `dsh headless` 跑一次视频解读，再把结果摘要发回聊天。

只用 Python 标准库，无需安装依赖。

    python3 bridge.py                      # 正式运行（需要 config.json）
    python3 bridge.py --simulate "<消息>"   # 不连 Telegram，本地模拟一条消息
    python3 bridge.py --simulate "<消息>" --dry-run   # 连 dsh 也不真跑
"""
import argparse
import glob
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import uuid
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
STATE_PATH = HERE / "state.json"
LOG_DIR = HERE / "logs"
PROMPT_PATH = HERE / "prompt.md"
PATCH_PATH = HERE / "dsh-headless.patch.yml"

DEFAULTS = {
    "bot_token": "",
    "allowed_chat_ids": [],
    # 留空表示自动查找（见 find_dsh）；找不到时在 config.json 里写上完整路径。
    "dsh_bin": "",
    # 归档目录 = DSH 的工作区（它能读写这里）。必须和本仓库分开，见 check_workdir。
    "workdir": str(Path.home() / "视频监控"),
    "permission_mode": "workspace-write",
    "add_dirs": [],
    "timeout_minutes": 45,
    # chat id -> 这个人在菜卡里记成谁（如 "我"）。没写的记成"未标注"。
    "chat_labels": {},
    "allowed_domains": [
        "douyin.com",
        "iesdouyin.com",
        "xiaohongshu.com",
        "xhslink.com",
        "xhslink.cn",
        "bilibili.com",
        "b23.tv",
        "youtube.com",
        "youtu.be",
    ],
}

# 只接受 URL 里的安全字符：链接之外的消息文字一律不会进入给 agent 的任务。
URL_RE = re.compile(r"https?://[A-Za-z0-9\-._~:/?#@!$&*+,;=%]+")
TG_LIMIT = 3900
DISH_TYPES = ["汤", "主菜", "蔬菜", "主食", "甜品", "饮品"]
# 消息开头写这些词可以手动指定方向；其余文字一律不传给 agent。
DIRECTION_WORDS = {"ai": "AI", "菜": "美食", "美食": "美食", "菜谱": "美食"}
IMG_RE = re.compile(r"^【图】\s*(.+?)\s*$", re.M)
MAX_PHOTOS = 6


IS_WINDOWS = os.name == "nt"

# Windows 控制台默认不是 UTF-8，不改的话中文日志会乱码甚至报错。
# 用 pythonw 后台运行时 stdout 是 None，跳过即可。
for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass


def find_dsh(configured=""):
    """找到 dsh 命令行。顺序：config.json 里写的 → 各平台的默认安装位置 → PATH 里的。"""
    if configured:
        return configured if Path(configured).exists() else None
    if IS_WINDOWS:
        patterns = []
        for var in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(var)
            if not base:
                continue
            for sub in ("Programs\\*DeepSeek*", "*DeepSeek*"):
                for name in ("dsh.cmd", "dsh.exe", "dsh.bat"):
                    patterns.append(os.path.join(base, sub, "resources", "runtime", "cli", "bin", name))
    else:
        patterns = [
            "/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh",
            str(Path.home() / "Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"),
        ]
    for pattern in patterns:
        for hit in glob.glob(pattern):
            return hit
    # 默认位置都没有才查 PATH：别的软件也可能叫 dsh（比如 dancer's shell）。
    return shutil.which("dsh")


def keep_awake():
    """Windows：运行期间阻止系统闲置睡眠（屏幕仍可熄灭）。macOS 由自启项里的 caffeinate 负责。"""
    if not IS_WINDOWS:
        return
    try:
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    except Exception:
        pass


def kill_tree(proc):
    """超时后结束 dsh 和它启动的所有子进程（浏览器、下载器等）。
    只杀 dsh 本身的话，子进程还占着输出管道，脚本会一直卡到它们自己结束。"""
    if IS_WINDOWS:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        try:
            os.killpg(proc.pid, 9)  # dsh 用 start_new_session 启动，进程组 id 就是它的 pid
        except OSError:
            proc.kill()


def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    LOG_DIR.mkdir(exist_ok=True)
    with open(LOG_DIR / "bridge.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_config(require_token=True):
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    elif require_token:
        sys.exit("缺少 config.json：复制 config.example.json 为 config.json 并填入 bot_token。")
    if require_token and not cfg["bot_token"]:
        sys.exit("config.json 里的 bot_token 还是空的。")
    cfg["workdir"] = str(Path(cfg["workdir"]).expanduser())
    check_workdir(cfg)
    dsh = find_dsh(cfg["dsh_bin"])
    if not dsh and require_token:  # --simulate --dry-run 不需要 dsh
        sys.exit(DSH_MISSING)
    cfg["dsh_bin"] = dsh or ""
    return cfg


DSH_MISSING = ("找不到 dsh 命令行。请确认已安装 DeepSeek Harness；"
               "如果装在非默认位置，在 config.json 里加一项 \"dsh_bin\": \"dsh 的完整路径\"。")


def check_workdir(cfg):
    """本仓库（含 token 和开机常驻运行的 bridge.py）不能落在 DSH 可写的目录里，
    否则抓到的网页里一段注入指令就可能读走 token 或改掉沙箱外运行的代码。"""
    dirs = [Path(cfg["workdir"])] + [Path(d).expanduser() for d in cfg["add_dirs"]]
    for d in dirs:
        d = d.resolve()
        if HERE == d or d in HERE.parents:
            sys.exit(f"不安全：本仓库 {HERE} 位于 DSH 可写的目录 {d} 之内。\n"
                     "请把仓库放到归档目录之外（例如 ~/telegram-bridge），或修改 config.json 的 workdir。")


def load_state():
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    return {"offset": 0}


def save_state(state):
    STATE_PATH.write_text(json.dumps(state), encoding="utf-8")


def extract_links(text, allowed_domains):
    """返回 (可处理的链接, 被拒的链接)。"""
    ok, rejected = [], []
    for raw in URL_RE.findall(text or ""):
        url = raw.rstrip(".,;:!?")
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        if any(host == d or host.endswith("." + d) for d in allowed_domains):
            if url not in ok:
                ok.append(url)
        else:
            rejected.append(url)
    return ok, rejected


def pick_direction(text):
    """只看消息的第一个词：是约定的方向词才算数，否则交给 agent 自动判断。"""
    words = (text or "").strip().split()
    first = words[0].lstrip("#").lower() if words else ""
    return DIRECTION_WORDS.get(first, "自动")


def build_task(url, direction="自动", sender="未标注"):
    return (PROMPT_PATH.read_text(encoding="utf-8")
            .replace("{{URL}}", url)
            .replace("{{DIRECTION}}", direction)
            .replace("{{SENDER}}", sender))


def split_photos(text, workdir):
    """把回复里的【图】行拆出来，只放行工作目录内真实存在的图片。"""
    root = Path(workdir).resolve()
    photos = []
    for rel in IMG_RE.findall(text):
        try:
            path = (root / rel).resolve()
            path.relative_to(root)
        except (ValueError, OSError):
            continue
        if (path.is_file() and path.suffix.lower() in (".jpg", ".jpeg", ".png")
                and path.stat().st_size < 9_000_000 and path not in photos):
            photos.append(path)
    clean = re.sub(r"\n{3,}", "\n\n", IMG_RE.sub("", text)).strip()
    return clean, photos[:MAX_PHOTOS]


def load_cards(workdir):
    cards = []
    for f in sorted(Path(workdir).glob("美食/菜卡/*/*/菜卡.json")):
        try:
            card = json.loads(f.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        if isinstance(card, dict) and card.get("菜名"):
            cards.append(card)
    return cards


def format_pool(cards, dish_type=None):
    if dish_type:
        cards = [c for c in cards if c.get("类型") == dish_type]
    if not cards:
        return "候选池里还没有" + (dish_type or "菜") + "。"
    lines = []
    for t in DISH_TYPES + ["其他"]:
        group = [c for c in cards if (c.get("类型") if c.get("类型") in DISH_TYPES else "其他") == t]
        if not group:
            continue
        lines.append(f"【{t}】{len(group)} 道")
        for c in group:
            who = c.get("转发人") or "未标注"
            author = (c.get("数据") or {}).get("作者") or "?"
            lines.append(f"{c.get('菜名')}｜{c.get('做法', '')}")
            lines.append(f"  {who}转 · @{author} · {c.get('链接', '')}")
        lines.append("")
    return "\n".join(lines).strip()


def run_dsh(cfg, url, direction="自动", sender="未标注", dry_run=False):
    """跑一次解读，返回 (是否成功, 回给用户的文字)。"""
    cmd = [
        cfg["dsh_bin"], "headless",
        "--patch", str(PATCH_PATH),
        "--permission-mode", cfg["permission_mode"],
        "--approval-policy", "never",
    ]
    for d in cfg["add_dirs"]:
        cmd += ["--add-dir", d]
    cmd.append("-")  # 任务正文走 stdin
    task = build_task(url, direction, sender)
    if not dry_run and not cfg["dsh_bin"]:
        return False, DSH_MISSING
    if dry_run:
        return True, "[dry-run] 将执行：\n" + " ".join(cmd) + "\n\n任务正文（前 400 字）：\n" + task[:400]

    LOG_DIR.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    err_path = LOG_DIR / f"dsh-{stamp}.stderr.log"
    started = time.time()
    try:
        with open(err_path, "w", encoding="utf-8") as err:
            # 明确用 UTF-8 收发：Windows 的默认编码不是 UTF-8，不指定会把中文读成乱码。
            proc = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
                encoding="utf-8", errors="replace", cwd=cfg["workdir"],
                start_new_session=not IS_WINDOWS,
            )
            try:
                stdout, _ = proc.communicate(task, timeout=cfg["timeout_minutes"] * 60)
            except subprocess.TimeoutExpired:
                kill_tree(proc)
                proc.communicate()
                return False, f"超时（{cfg['timeout_minutes']} 分钟）已中止。日志：{err_path.name}"
    except OSError as e:
        return False, f"启动 dsh 失败：{e}"
    mins = (time.time() - started) / 60
    out = (stdout or "").strip()
    if proc.returncode != 0:
        tail = err_path.read_text(encoding="utf-8", errors="replace").strip()[-600:]
        home = str(Path.home())  # 回执会发到聊天里，别带出本机用户名
        return False, (f"dsh 退出码 {proc.returncode}（用时 {mins:.1f} 分钟）。\n{out[-800:]}\n"
                       f"--- 日志末尾 ---\n{tail}").replace(home, "~")
    return True, f"{out or '（dsh 没有输出内容）'}\n\n用时 {mins:.1f} 分钟"


# ---------------- Telegram ----------------

class Telegram:
    def __init__(self, token):
        self.base = f"https://api.telegram.org/bot{token}/"

    def call(self, method, params, timeout=20):
        data = urllib.parse.urlencode(params).encode()
        req = urllib.request.Request(self.base + method, data=data)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.loads(r.read().decode())
        if not body.get("ok"):
            raise RuntimeError(f"Telegram {method} 失败：{body.get('description')}")
        return body["result"]

    def send(self, chat_id, text):
        for i in range(0, max(len(text), 1), TG_LIMIT):
            try:
                self.call("sendMessage", {
                    "chat_id": chat_id,
                    "text": text[i:i + TG_LIMIT],
                    "disable_web_page_preview": "true",
                })
            except Exception as e:  # 发不出去不能拖垮主循环
                log(f"发送消息失败：{type(e).__name__}")


    def send_photo(self, chat_id, path, caption=""):
        boundary = uuid.uuid4().hex
        parts = []
        for name, value in (("chat_id", str(chat_id)), ("caption", caption[:900])):
            parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
                          f"{value}\r\n").encode())
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; '
                      f'filename="photo{path.suffix.lower()}"\r\n'
                      "Content-Type: application/octet-stream\r\n\r\n").encode())
        parts.append(path.read_bytes())
        parts.append(f"\r\n--{boundary}--\r\n".encode())
        req = urllib.request.Request(self.base + "sendPhoto", data=b"".join(parts))
        req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                r.read()
        except Exception as e:
            log(f"发送图片失败：{type(e).__name__}")


class Printer:
    """--simulate 时代替 Telegram，把回复打印出来。"""

    def send(self, chat_id, text):
        print(f"\n===== bot 回复 =====\n{text}\n====================", flush=True)

    def send_photo(self, chat_id, path, caption=""):
        print(f"[图片] {path}（{caption}）", flush=True)


# ---------------- 主逻辑 ----------------

class Bridge:
    def __init__(self, cfg, out, dry_run=False):
        self.cfg, self.out, self.dry_run = cfg, out, dry_run
        self.jobs = queue.Queue()
        self.current = None
        threading.Thread(target=self.worker, daemon=True).start()

    def worker(self):
        while True:
            chat_id, url, direction = self.jobs.get()
            self.current = url
            sender = self.cfg["chat_labels"].get(str(chat_id), "未标注")
            log(f"开始处理 {url}（方向：{direction}）")
            self.out.send(chat_id, f"▶️ 开始处理：{url}" + ("" if direction == "自动" else f"\n按「{direction}」方向"))
            ok, text = run_dsh(self.cfg, url, direction, sender, self.dry_run)
            log(f"{'完成' if ok else '失败'} {url}")
            text, photos = split_photos(text, self.cfg["workdir"])
            self.out.send(chat_id, ("✅ " if ok else "❌ ") + text)
            for photo in photos:
                self.out.send_photo(chat_id, photo, photo.parent.name)
            self.current = None
            self.jobs.task_done()

    def handle(self, chat_id, text):
        allowed = self.cfg["allowed_chat_ids"]
        if chat_id not in allowed:
            # 未授权的聊天：只告知 chat id，绝不执行任何任务。
            log(f"拒绝未授权聊天 {chat_id}")
            self.out.send(chat_id, (
                f"这个聊天还没被授权。chat id：{chat_id}\n"
                "如果这是你本人，把这个数字填进 config.json 的 allowed_chat_ids，然后重启 bridge.py。"
            ))
            return
        cmd = (text or "").strip().split()[0].lower() if (text or "").strip() else ""
        if cmd in ("/start", "/help"):
            self.out.send(chat_id, (
                "把视频链接（或整段分享文案）发给我，我会排队处理。\n"
                "· AI 类视频：做深度解读，回要点\n"
                "· 菜谱视频：整理成菜卡，回「菜名｜做法」和成品图\n"
                "方向自动判断；想指定就在消息最前面写「菜」或「AI」再空一格。\n\n"
                "候选 —— 列出攒下的全部菜\n"
                "候选 主菜 —— 只看某一类（" + "、".join(DISH_TYPES) + "）\n"
                "/status —— 查看队列"
            ))
            return
        if cmd in ("候选", "/候选", "/pool"):
            words = text.strip().split()
            dish_type = words[1] if len(words) > 1 else None
            if dish_type and dish_type not in DISH_TYPES:
                self.out.send(chat_id, "类型只能是：" + "、".join(DISH_TYPES))
                return
            self.out.send(chat_id, format_pool(load_cards(self.cfg["workdir"]), dish_type))
            return
        if cmd == "/status":
            self.out.send(chat_id, f"正在处理：{self.current or '无'}\n排队中：{self.jobs.qsize()} 条")
            return
        links, rejected = extract_links(text, self.cfg["allowed_domains"])
        if not links:
            hint = f"（{len(rejected)} 个链接不在支持的站点内）" if rejected else ""
            self.out.send(chat_id, "没找到可处理的视频链接" + hint)
            return
        direction = pick_direction(text)
        for url in links:
            self.jobs.put((chat_id, url, direction))
        waiting = self.jobs.qsize() - (0 if self.current else 1)
        self.out.send(chat_id, f"📥 收到 {len(links)} 条链接" + (f"，前面还有 {waiting} 条在排队" if waiting > 0 else ""))


def poll_forever(cfg):
    keep_awake()
    tg = Telegram(cfg["bot_token"])
    me = tg.call("getMe", {})
    log(f"已连接 bot @{me.get('username')}，等待消息…（Ctrl+C 退出）")
    if not cfg["allowed_chat_ids"]:
        log("allowed_chat_ids 为空：先在 Telegram 里给 bot 发任意消息，它会告诉你 chat id。")
    bridge = Bridge(cfg, tg)
    state = load_state()
    while True:
        try:
            updates = tg.call("getUpdates", {
                "offset": state["offset"], "timeout": 50,
                "allowed_updates": json.dumps(["message"]),
            }, timeout=70)
        except (urllib.error.URLError, TimeoutError, RuntimeError, OSError) as e:
            log(f"拉取消息出错（{type(e).__name__}），10 秒后重试")
            time.sleep(10)
            continue
        for up in updates:
            # 先记下 offset 再处理：宁可漏一条，也不让同一条消息反复触发任务。
            state["offset"] = up["update_id"] + 1
            save_state(state)
            msg = up.get("message") or {}
            chat_id = (msg.get("chat") or {}).get("id")
            if chat_id is None:
                continue
            bridge.handle(chat_id, msg.get("text") or msg.get("caption") or "")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--simulate", metavar="TEXT", help="本地模拟收到一条消息，不连 Telegram")
    ap.add_argument("--dry-run", action="store_true", help="不真正调用 dsh，只显示将要执行的命令")
    args = ap.parse_args()

    if args.simulate is not None:
        cfg = load_config(require_token=False)
        cfg["allowed_chat_ids"] = [0]
        bridge = Bridge(cfg, Printer(), args.dry_run)
        bridge.handle(0, args.simulate)
        bridge.jobs.join()
        return
    try:
        poll_forever(load_config())
    except KeyboardInterrupt:
        log("已退出")


if __name__ == "__main__":
    main()
