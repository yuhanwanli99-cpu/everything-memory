"""Local QR sign-in panel. Only the supplied transport knows how to reach QQ."""

import base64
import binascii
import math
import queue
import struct
import threading
import time
import tkinter as tk

_INK = "#15273B"
_MUTED = "#53667B"
_BLUE = "#2059B8"
_GREEN = "#087552"
_WARN = "#A14E0A"
_BG = "#F2F5F9"
_FONT = "Microsoft YaHei UI"
_STATES = {
    "starting": ("正在启动", "正在连接服务器上的 QQ，请稍候。", _BLUE),
    "login": ("等待扫码", "用手机 QQ 扫码并确认。可直接点击图中 QQ 的同意或刷新按钮。", _BLUE),
    "loaded": ("插件已加载", "正在等待 QQ 确认登录账号，尚未开始收件。", _BLUE),
    "ready": ("已登录", "小号后台收件中。聊天与个人记忆权限请在网页 QQ 面板核对。", _GREEN),
    "mismatch": ("账号不匹配", "当前登录账号与绑定的小号不一致，已暂停收件。请换回原小号。", _WARN),
    "offline": ("暂时离线", "无法确认 QQ 在线。请检查连接，窗口会自动重试。", _WARN),
}


def _fetch(request, action, results):
    # Never call Tcl from the worker or expose transport errors to the panel.
    try:
        result = request(action)
    except Exception:  # noqa: BLE001
        result = None
    results.put(result)


def _photo(master, encoded):
    if not isinstance(encoded, str) or not encoded or len(encoded) > 16_000_000:
        return None
    try:
        raw = base64.b64decode(encoded, validate=True)
        if raw[:8] != b"\x89PNG\r\n\x1a\n" or raw[12:16] != b"IHDR":
            return None
        w, h = struct.unpack_from(">II", raw, 16)
        if not (0 < w <= 8192 and 0 < h <= 8192 and w * h <= 12_000_000):
            return None
        return tk.PhotoImage(master=master, data=raw, format="png")
    except (ValueError, binascii.Error, struct.error, tk.TclError):
        return None


def _count(data, key):
    value = data.get(key)
    return str(value) if type(value) is int and 0 <= value <= 2**63 - 1 else "—"


class _Panel:
    def __init__(self, root, request):
        self.root = root
        self.request = request
        self.results = queue.SimpleQueue()
        self.timer = self.action = None
        self.original = self.shown = self.hit = None
        self.state = "starting"
        root.title("Everything · QQ 小号")
        root.configure(bg=_BG, padx=20, pady=15)
        width = min(680, root.winfo_screenwidth() - 48)
        height = min(850, root.winfo_screenheight() - 95)
        root.geometry(f"{width}x{height}")
        root.minsize(min(width, 480), min(height, 490))
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(2, weight=1)

        header = tk.Frame(root, bg=_BG)
        header.grid(row=0, column=0, sticky="ew")
        self._label(header, "QQ 小号", 16, _INK, "bold").pack(side="left")
        self.badge = self._label(header, "", 11, _BLUE, "bold")
        self.badge.pack(side="right")
        self.hint = self._label(root, "", 10)
        self.hint.grid(row=1, column=0, sticky="ew", pady=(5, 10))
        self.canvas = tk.Canvas(root, width=1, height=1, bg="white", bd=0, highlightthickness=0)
        self.canvas.grid(row=2, column=0, sticky="nsew")
        self.canvas.bind("<Configure>", self._resize)
        self.canvas.bind("<Button-1>", self._click)
        self.warning = self._label(
            root,
            "请只登录本人已授权的小号，只在获授权的群收件。第三方插件可接触消息，可能触发账号限制。"
            "小号可回复好友私聊和指定群内的真实 @。关闭窗口不影响服务器运行。",
            9,
        )
        self.warning.grid(row=3, column=0, sticky="ew", pady=10)
        self._wrap(width - 40)
        footer = tk.Frame(root, bg=_BG)
        footer.grid(row=4, column=0, sticky="ew")
        self.progress = self._label(footer, "正在连接…", 9)
        self.progress.pack(side="left")
        self._button(footer, "关闭窗口", self.close, "white", _INK).pack(side="right")
        self.refresh = self._button(footer, "刷新画面", self.view, _BLUE, "white")
        self.refresh.pack(side="right", padx=(4, 8))
        self._render({"state": "starting"})
        self.timer = root.after(0, self.view)

    @staticmethod
    def _label(parent, text, size, color=_MUTED, weight="normal"):
        return tk.Label(
            parent, text=text, font=(_FONT, size, weight), anchor="w", justify="left", fg=color, bg=_BG
        )

    @staticmethod
    def _button(parent, text, command, bg, fg):
        return tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground="#DDE8F7",
            activeforeground=_INK,
            font=(_FONT, 10),
            relief="flat",
            cursor="hand2",
            padx=13,
            pady=6,
        )

    def _wrap(self, width):
        for label in (self.hint, self.warning):
            label.configure(wraplength=max(width - 5, 220))

    def _resize(self, event):
        self._wrap(event.width)
        self._draw()

    def _clear(self):
        self.canvas.delete("all")
        self.canvas.configure(cursor="")
        self.original = self.shown = self.hit = None

    def _draw(self):
        c = self.canvas
        w, h = c.winfo_width(), c.winfo_height()
        c.delete("all")
        self.hit = self.shown = None
        if w < 2 or h < 2:
            return
        if self.state == "login" and self.original is not None:
            image = self.original
            divisor = math.ceil(max(image.width() / w, image.height() / h, 1))
            zoom = min(3, max(1, min(w // image.width(), h // image.height())))
            if divisor > 1:
                image = image.subsample(divisor)
            elif zoom > 1:
                image = image.zoom(zoom)
            x, y = (w - image.width()) // 2, (h - image.height()) // 2
            self.shown = image
            self.hit = x, y, divisor, zoom
            c.create_image(x, y, anchor="nw", image=image)
            c.configure(cursor="" if self.action else "hand2")
            return
        title, _, color = _STATES[self.state]
        if self.state == "login":
            title = "正在等待登录画面"
        y = h // 2
        c.create_text(
            w // 2,
            y - (58 if self.state == "ready" else 20),
            text=title,
            fill=color,
            font=(_FONT, 19, "bold"),
        )
        c.create_text(
            w // 2,
            y + 22,
            text=self.detail,
            fill=_MUTED,
            font=(_FONT, 10),
            justify="center",
            width=max(120, w - 20),
        )

    def _render(self, data):
        self._clear()
        state = data.get("state")
        self.state = state if isinstance(state, str) and state in _STATES else "offline"
        title, hint, color = _STATES[self.state]
        self.badge.configure(text="●  " + title, fg=color)
        self.hint.configure(text=hint)
        self.detail = "每 3 秒自动刷新"
        if self.state == "login":
            self.original = _photo(self.root, data.get("image"))
        elif self.state == "ready":
            counts = [_count(data, key) for key in ("accepted", "pending", "failed")]
            self.detail = f"群收件  {counts[0]}      待投递  {counts[1]}      失败  {counts[2]}"
            self.detail += (
                f"\n收到私聊  {_count(data, 'direct')}      收到提及  {_count(data, 'mention')}"
            )
            self.detail += (
                f"\n已生成  {_count(data, 'chat_answers')}      发送已确认  {_count(data, 'sent')}"
            )
            self.detail += f"\n未确认发送  {_count(data, 'unconfirmed')}      未通过会话核验  {_count(data, 'no_route')}"
            self.detail += "\n\n按本次进程统计，发送确认不代表对方已读。"
            age = data.get("seconds")
            if type(age) in (int, float) and 0 <= age <= 2**31:
                self.detail += f"\n上次心跳在 {int(age)} 秒前"
        self._draw()

    def _click(self, event):
        if self.action or self.state != "login" or self.hit is None:
            return
        x, y, divisor, zoom = self.hit
        dx, dy = event.x - x, event.y - y
        if 0 <= dx < self.shown.width() and 0 <= dy < self.shown.height():
            self._start(f"click:{dx * divisor // zoom}:{dy * divisor // zoom}")

    def view(self):
        self._start("view")

    def _start(self, action):
        if self.action:
            return
        if self.timer is not None:
            self.root.after_cancel(self.timer)
        self.action = action
        self.canvas.configure(cursor="")
        self.refresh.configure(state="disabled")
        self.progress.configure(text="正在刷新…" if action == "view" else "正在更新登录画面…")
        threading.Thread(target=_fetch, args=(self.request, action, self.results), daemon=True).start()
        self.timer = self.root.after(60, self._poll)

    def _poll(self):
        try:
            data = self.results.get_nowait()
        except queue.Empty:
            self.timer = self.root.after(60, self._poll)
            return
        action, self.action = self.action, None
        self.timer = None
        if not isinstance(data, dict):
            data = {"state": "offline"}
        if action != "view" and "state" not in data:
            self._clear()
            self.view()
            return
        self._render(data)
        self.progress.configure(text=time.strftime("%H:%M:%S") + " 更新  ·  每 3 秒刷新")
        self.refresh.configure(state="normal")
        self.timer = self.root.after(3000, self.view)

    def close(self):
        if self.timer is not None:
            self.root.after_cancel(self.timer)
        self._clear()
        self.root.destroy()


def run(request):
    """Open the panel on the main thread and return once the local window closes."""
    root = tk.Tk()
    _Panel(root, request)
    root.mainloop()
