import argparse
import sys
from pathlib import Path

import httpx

from . import launcher
from .config import EXERCISES, Settings
from .errors import Rejected


def main():
    commands = None
    if EXERCISES:
        from dev.exercises import commands

    parser = argparse.ArgumentParser(description="双成员本地调度器")
    parser.add_argument(
        "command",
        nargs="?",
        default="open",
        choices=("open", "choose", "serve", "stop", "login", "listen", "hint", "setup")
        + (commands.COMMANDS if commands else ()),
    )
    parser.add_argument("--config", type=Path)
    if commands:
        parser.add_argument("--agent")
        parser.add_argument("--serve", action="store_true", help="演示结束后打开独立的模拟控制台服务")
    args = parser.parse_args()
    if commands and (args.command in commands.COMMANDS or (args.command == "stop" and not args.config)):
        return commands.run(args, parser)
    settings = Settings.load(args.config)
    if args.command in {"open", "choose"}:
        from committee.console import welcome

        if args.config:
            parser.error("启动器用于默认本机项目")
        if args.command == "choose":
            welcome.choose()
        else:
            welcome.run()
        return
    if args.command == "setup":
        from committee.clients import setup_windows

        if args.config:
            parser.error("Windows 安装入口用于默认本机项目")
        setup_windows.run(launcher.data_dir(settings))
        return
    if args.command in ("listen", "hint"):
        from committee.clients import bridge

        operation = bridge.hook if args.command == "hint" else bridge.run
        operation(settings, launcher.data_dir(settings))
        return
    if args.command == "stop":
        launcher.stop_service(settings)
        return
    if args.command == "serve":
        launcher.serve(settings)
    elif args.command == "login":
        launcher.copy(launcher.key(launcher.data_dir(settings)))
        print(f"委员长凭据已复制。只粘贴到 {settings.origin} 登录栏，使用后清空剪贴板。")


def run_cli():
    try:
        if getattr(sys, "frozen", False) and sys.argv[1:] == ["--launcher-check"]:
            from committee.console import welcome

            welcome.check()
        else:
            main()
    except (Rejected, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    except (OSError, EOFError, httpx.HTTPError, ValueError) as exc:
        print(f"操作失败 ({type(exc).__name__})。请检查服务、配置和本机数据目录。", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    run_cli()
