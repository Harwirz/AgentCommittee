import argparse
import sys
from pathlib import Path

import httpx

from . import launcher
from .config import Settings
from .errors import Rejected


def main():
    parser = argparse.ArgumentParser(description="双成员本地调度器")
    parser.add_argument(
        "command",
        nargs="?",
        default="open",
        choices=(
            "open",
            "choose",
            "serve",
            "stop",
            "login",
            "probe",
            "check",
            "access",
            "lab-review",
            "demo",
            "arm",
            "disarm",
            "sidecar",
            "listen",
            "hint",
            "setup",
        ),
    )
    parser.add_argument("--config", type=Path)
    parser.add_argument("--agent")
    parser.add_argument("--serve", action="store_true", help="演示结束后打开独立的模拟控制台服务")
    args = parser.parse_args()
    if args.command == "demo":
        from .demo import run

        team = run()
        if args.serve:
            launcher.serve(team.settings, team)
        return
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
    if args.command == "lab-review":
        from . import lab

        with launcher.admin_client(settings) as client:
            lab.finish_review(client, launcher.copy)
        return
    if args.command in ("arm", "disarm", "sidecar"):
        from committee.clients import sidecar

        sidecar.run(settings, args.command, args.agent or "antigravity")
        return
    if args.command == "stop":
        if not args.config:
            choice = input("1. 实机服务   2. 模拟演示   其他输入取消 > ").strip()
            if choice == "2":
                from .demo import demo_settings

                settings = demo_settings()
            elif choice != "1":
                return
        launcher.stop_service(settings)
        return
    if args.command == "access":
        print("1. Codex   2. Antigravity   3. 组长登录   4. 联调结果   5. 演示登录")
        print("6. 向两个已配对的原窗口各发一条干预测试题并复制收件指令")
        print("7. Codex 原窗口本轮收件   8. Antigravity 原窗口本轮收件（仅替换对应旧票）")
        print("9. 标准均值练习 · 单轮限时验收（换角待复核时只为复核者生成指令）")
        print("10. 已验证的 Antigravity 空闲原窗口 · 单条编号授权    11. 清除未取走的授权")
        print("1 / 2 将立即废止对应旧绑定，并复制一次性测试指令。")
        print("12. 撤销所有浏览器的登录授权")
        choice = input("选择操作 [1-12] > ").strip()
        if choice == "12":
            if input("所有网页均须重新登录，确认请输入 Y > ").strip().lower() == "y":
                with launcher.admin_client(settings) as client:
                    client.post("/api/forget_all", json={}).raise_for_status()
                print("本项目的浏览器授权均已撤销。")
            return
        if choice in {"10", "11"}:
            from committee.clients import sidecar

            sidecar.run(settings, "arm" if choice == "10" else "disarm")
            return
        if choice == "9":
            from . import lab

            with launcher.admin_client(settings) as client:
                lab.start(client, launcher.copy)
            return
        if choice in {"1", "2"}:
            args.command = "probe"
            args.agent = "codex" if choice == "1" else "antigravity"
        elif choice in {"7", "8"}:
            launcher.entry(settings, "codex" if choice == "7" else "antigravity")
            return
        elif choice == "6":
            from .trial import prepare

            with launcher.admin_client(settings) as client:
                launcher.copy(prepare(client))
            print("指令已复制。保留两个原聊天，先等 30 秒，观察是否自动收到。")
            print("在各自原聊天粘贴后，发送前在末尾加上自己选的 2 到 9 之间的整数。两边选不同数。")
            print("只需在原聊天发送一次。选 4 查看结果。再次选 6 只复制已有指令。")
            return
        elif choice == "5":
            from .demo import demo_settings

            settings = demo_settings()
            args.command = "login"
        elif choice in {"3", "4"}:
            args.command = "login" if choice == "3" else "check"
        else:
            return
    if args.command == "serve":
        launcher.serve(settings)
    elif args.command == "login":
        launcher.copy(launcher.key(launcher.data_dir(settings)))
        print(f"组长凭据已复制。只粘贴到 {settings.origin} 登录栏，使用后清空剪贴板。")
    elif args.command == "check":
        launcher.check(settings)
    elif args.command == "probe":
        if args.agent not in {m.agent_id for m in settings.members}:
            parser.error("请指定 --agent 和有效成员名")
        launcher.probe(settings, args.agent)


def run_cli():
    try:
        if getattr(sys, "frozen", False) and sys.argv[1:] == ["--launcher-check"]:
            from committee.console import welcome

            welcome.check()
        elif getattr(sys, "frozen", False) and sys.argv[1:] == ["--demo-check"]:
            from .demo import bundled_check

            bundled_check()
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
