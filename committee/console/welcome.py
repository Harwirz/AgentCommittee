"""The desktop launcher. No transcript, credential or user-supplied URL crosses a command line."""

import os
import sqlite3
import sys
import threading
import time
import webbrowser
from concurrent.futures import Future
from contextlib import closing
from pathlib import Path

import httpx

from committee import __version__, launcher
from committee.config import Settings
from committee.console.panel import bound, identify, origin
from committee.errors import Rejected, require


def locate(settings):
    directory = launcher.data_dir(settings)
    try:
        with bound(settings.port):
            return None
    except Rejected:
        pass
    try:
        secret = launcher.key(directory)
        with httpx.Client(base_url=settings.origin, timeout=2, trust_env=False) as client:
            info = identify(client, secret)
        if info["port"] != settings.port:
            with httpx.Client(base_url=origin(info["port"]), timeout=2, trust_env=False) as client:
                require(
                    identify(client, secret)["instance"] == info["instance"],
                    "instance",
                    "控制台与本机服务不匹配。",
                )
        return info
    except (OSError, ValueError, httpx.HTTPError, Rejected) as exc:
        raise Rejected(
            "occupied",
            f"通信端口 {settings.port} 被占用或服务还在启动。旧版运行中请先在原控制台的设置中停止服务。请勿向未知页面粘贴密钥。",
        ) from exc


def launch(settings, start=launcher.spawn, *, timeout=35):
    # Serialize the check + launch window even when a shortcut is double-clicked.
    directory = launcher.data_dir(settings)
    directory.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(directory / "launch.lock", timeout=timeout)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        return _open(settings, start, timeout)


def _open(settings, start, timeout):
    info = locate(settings)
    if info:
        return info
    process = start("serve")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(0.25)
        try:
            info = locate(settings)
        except Rejected:
            continue
        if info:
            return info
        if process.poll() is not None:
            break
    raise Rejected("startup", "服务尚未就绪。请检查数据目录权限和诊断信息，再点重试。")


def shortcut(folder=None):
    import pythoncom
    from win32com.shell import shell, shellcon

    root = (
        Path(sys.executable).resolve().parents[1]
        if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parents[2]
    )
    portable = bool(getattr(sys, "frozen", False))
    target = root / ("AgentCommittee.exe" if portable else "AgentCommittee.cmd")
    require(target.is_file(), "shortcut", "启动文件缺失，请检查安装目录。")
    if folder is None:
        folder = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_DESKTOPDIRECTORY, None, 0))
    file = folder / "Agent Committee.lnk"
    require(not file.exists() and not file.is_symlink(), "shortcut", "已有同名快捷方式，已保留。")
    link = pythoncom.CoCreateInstance(
        shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink
    )
    link.SetPath(str(target))
    link.SetWorkingDirectory(str(root))
    link.SetShowCmd(1 if portable else 7)
    link.SetDescription("打开本机 Agent Committee 委员长控制台")
    link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(file), 0)
    return file


def choose():
    import tkinter as tk
    from tkinter.filedialog import askdirectory

    root = tk.Tk()
    root.withdraw()
    try:
        selected = askdirectory(title="选择 Codex 本地项目", mustexist=True, parent=root)
        if selected:
            sys.stdout.buffer.write(str(Path(selected)).encode("utf-8"))
    finally:
        root.destroy()


def window(root, settings, *, opener=webbrowser.open):
    import tkinter as tk
    from tkinter import ttk

    directory = launcher.data_dir(settings)
    root.title("Agent Committee")
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        root.iconbitmap(default=sys.executable)
    root.resizable(False, False)
    style = ttk.Style(root)
    style.configure("AC.TButton", font=("Microsoft YaHei UI", 10), padding=(10, 6))
    frame = ttk.Frame(root, padding=(24, 19))
    frame.grid()
    title = tk.StringVar(value="正在检查本机服务…")
    detail = tk.StringVar()
    status = tk.StringVar()
    ttk.Label(
        frame,
        text="Agent Committee    v" + __version__,
        foreground="#af381d",
        font=("Segoe UI Semibold", 11),
    ).grid(sticky="w")
    ttk.Label(frame, textvariable=title, font=("Microsoft YaHei UI", 15, "bold")).grid(
        sticky="w", pady=(6, 4)
    )
    ttk.Label(frame, textvariable=detail, wraplength=435, font=("Microsoft YaHei UI", 10)).grid(
        sticky="w"
    )
    actions = ttk.Frame(frame)
    actions.grid(sticky="w", pady=(17, 5))
    tools = ttk.Frame(frame)
    tools.grid(sticky="w")
    ttk.Label(
        frame,
        textvariable=status,
        wraplength=435,
        foreground="#604536",
        font=("Microsoft YaHei UI", 10),
    ).grid(sticky="w", pady=(11, 0))
    ttk.Label(
        frame,
        text="关掉这个窗口不影响协作。停止服务和插件管理在网页「设置」。",
        font=("Microsoft YaHei UI", 9),
    ).grid(sticky="w", pady=(7, 0))

    def guard(action):
        def wrapped():
            try:
                action()
            except (RuntimeError, Rejected) as exc:
                status.set(str(exc))
            except Exception as exc:
                status.set(f"操作未完成（{type(exc).__name__}）。请核对当前安装和文件权限。")

        return wrapped

    def button(parent, text, action):
        control = ttk.Button(parent, text=text, style="AC.TButton", command=guard(action))
        control.pack(side="left", padx=(0, 7))
        return control

    def present(result, *, open_browser):
        # The UI thread owns all Tk calls, including error reporting.
        primary.configure(state="normal")
        offline.configure(state="normal")
        try:
            info = result.result()
        except Rejected as exc:
            title.set("暂时无法打开控制台")
            detail.set(str(exc))
            primary.configure(text="重试")
            return
        except Exception:
            title.set("启动未完成")
            detail.set("请检查数据目录权限和服务状态。")
            primary.configure(text="重试")
            raise
        url = origin(info["port"])
        title.set("控制台已就绪")
        detail.set(url + "     ·     服务 v" + info["version"] + "   " + info["instance"])
        primary.configure(text="打开控制台")
        copy_button.configure(state="normal")
        if open_browser and not opener(url + "/"):
            status.set("请在浏览器手动打开上面的本机地址。")
        elif info["version"] != __version__:
            status.set("当前服务与启动器版本不同。请在设置中停止旧服务，再打开控制台。")
        else:
            status.set("首次使用请复制密钥，在控制台登录并勾选保持登录。")

    def check_service(*, open_browser=False):
        if primary.instate(["disabled"]):
            return
        title.set("正在核实本机服务…")
        detail.set("首次升级会检查和备份现有数据，请稍候。")
        status.set("")
        for control in (copy_button, primary, offline):
            control.configure(state="disabled")
        result = Future()

        def prepare():
            try:
                result.set_result(launch(settings))
            except Exception as exc:
                result.set_exception(exc)

        def poll():
            if not result.done():
                root.after(60, poll)
                return
            guard(lambda: present(result, open_browser=open_browser))()

        threading.Thread(target=prepare, daemon=True).start()
        root.after(25, poll)

    def copy():
        info = locate(settings)
        require(info, "offline", "服务已停止，请先打开控制台。")
        launcher.copy(launcher.key(directory))
        status.set("已复制。只粘贴到 " + origin(info["port"]) + " 的委员长登录框。")

    def diagnostics():
        try:
            info = locate(settings)
            reason = (
                f"已核实服务 {info['instance']}，网页端口 {info['port']}。" if info else "服务未启动。"
            )
        except Rejected as exc:
            reason = str(exc)
        status.set(reason + f" 通信端口 {settings.port}。数据目录 {directory.parent}")

    def show_folder():
        directory.mkdir(parents=True, exist_ok=True)
        os.startfile(directory.parent)

    def maintenance(reset):
        from tkinter import messagebox

        from committee.storage.layout import Layout
        from committee.storage.upgrade import Upgrade

        layout = Layout(directory)
        with launcher.instance_lock(directory):
            require(layout.active, "offline", "请完成首次启动后再维护数据。")
            if reset:
                if messagebox.askokcancel(
                    "重置委员长密钥",
                    "旧密钥和所有浏览器登录失效。保留连线、历史和直达设置。",
                    parent=root,
                    default="cancel",
                ):
                    layout.reset()
                    status.set("已重置。重新打开控制台并复制新密钥。")
            elif messagebox.askokcancel(
                "回退升级",
                "仅在没有新记录或配置变化时恢复旧版入口。完成后请运行旧版，切勿直接重开新版。",
                parent=root,
                default="cancel",
            ):
                Upgrade(layout, settings).rollback()
                status.set("已恢复升级前入口。请关闭启动器，改用旧版。")

    primary = button(actions, "打开控制台", lambda: check_service(open_browser=True))
    copy_button = button(actions, "复制委员长密钥", copy)
    copy_button.configure(state="disabled")
    button(actions, "创建桌面快捷方式", lambda: status.set("已创建 " + shortcut().name))
    button(tools, "打开数据目录", show_folder)
    button(tools, "查看诊断", diagnostics)
    maintenance_menu = tk.Menu(root, tearoff=False)
    maintenance_menu.add_command(label="重置委员长密钥…", command=guard(lambda: maintenance(True)))
    maintenance_menu.add_command(label="回退到升级前…", command=guard(lambda: maintenance(False)))
    offline = ttk.Menubutton(tools, text="离线维护", menu=maintenance_menu)
    offline.pack(side="left")
    return guard(check_service)


def run():
    import tkinter as tk

    root = tk.Tk()
    root.after(50, window(root, Settings()))
    root.mainloop()


def check():
    import tkinter as tk

    root = tk.Tk()
    root.withdraw()
    try:
        window(root, Settings(), opener=lambda _: False)
        root.update_idletasks()
        print("launcher-ready")
    finally:
        root.destroy()
