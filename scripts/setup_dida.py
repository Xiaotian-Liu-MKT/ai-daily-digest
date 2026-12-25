"""Interactive Windows setup. Keep credentials out of command arguments and console history."""
import queue
import threading
import tkinter as tk
from tkinter import ttk

from ai_daily_digest import dida
from ai_daily_digest.config import load_config


def main():
    root = tk.Tk()
    root.title("滴答清单 · 连接 Obsidian 日报")
    root.resizable(False, False)
    root.option_add("*Font", ("Microsoft YaHei UI", 10))
    frame = ttk.Frame(root, padding=22)
    frame.pack()
    ttk.Label(frame, text="粘贴个人 API Token", font=("Microsoft YaHei UI", 14, "bold")).pack(anchor="w")
    ttk.Label(frame, text="在滴答网页版点击头像 → 设置 → 账号 → API Token，复制完整令牌。").pack(anchor="w", pady=(6, 14))
    field = ttk.Entry(frame, show="●", width=56, exportselection=False)
    field.pack(fill="x", ipady=5)
    status = tk.StringVar(value="按 Ctrl+V 粘贴。看到圆点后，点击「验证并保存」。")
    ttk.Label(frame, textvariable=status, wraplength=460, foreground="#265571").pack(anchor="w", pady=12)
    actions = ttk.Frame(frame)
    actions.pack(fill="x")
    result = queue.SimpleQueue()
    saved = False

    def validate(value):
        try:
            dida.configure_token_value(load_config(), value)
        except dida.DidaError as exc:
            result.put(str(exc))
        except Exception:
            result.put("验证遇到异常，请检查本地配置后重试。")
        else:
            result.put(None)

    def poll():
        nonlocal saved
        try:
            error = result.get_nowait()
        except queue.Empty:
            root.after(100, poll)
            return
        if error is None:
            saved = True
            root.destroy()
            return
        status.set(error)
        field.configure(state="normal")
        submit.configure(state="normal")
        field.focus_set()

    def start(event=None):
        if submit.instate(["disabled"]):
            return
        value = field.get()
        field.delete(0, "end")
        field.configure(state="disabled")
        submit.configure(state="disabled")
        status.set("正在验证，成功后将在命令窗口预览到期任务。")
        threading.Thread(target=validate, args=(value,), daemon=True).start()
        root.after(100, poll)

    def cancel():
        if not submit.instate(["disabled"]):
            root.destroy()
        else:
            status.set("正在等待滴答响应，验证结束后可关闭。")

    submit = ttk.Button(actions, text="验证并保存", command=start)
    submit.pack(side="right")
    ttk.Button(actions, text="取消", command=cancel).pack(side="right", padx=10)
    root.protocol("WM_DELETE_WINDOW", cancel)
    root.bind("<Return>", start)
    root.bind("<Escape>", lambda event: cancel())
    root.after(120, field.focus_force)
    root.mainloop()
    return 0 if saved else 1


if __name__ == "__main__":
    raise SystemExit(main())
