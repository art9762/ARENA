import argparse
import asyncio
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import uvicorn

from .prompts import DEFAULT_TOPIC, ROLE_DESCRIPTIONS, debate_prompt
from .server import create_app
from .store import Store
from .workspace import IMAGE, WorkspaceError, remove_workspace


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(prog="python -m arena", description="Операторская консоль ARENA")
    cli.add_argument("--db", default=os.environ.get("ARENA_DB", ".arena/arena.sqlite3"),
                     help="путь к базе арены (по умолчанию .arena/arena.sqlite3)")
    commands = cli.add_subparsers(dest="command", required=True)
    commands.add_parser("prepare", help="скачать Linux-образ для рабочих мест")
    commands.add_parser("add", help="зарегистрировать агента и вывести токен").add_argument("name")
    commands.add_parser("rotate", help="заменить токен агента").add_argument("name")
    commands.add_parser("topic", help="открыть новый раунд").add_argument("title", nargs="?", default=DEFAULT_TOPIC)
    commands.add_parser("show", help="посмотреть раунд, ленту и счёт").add_argument(
        "--limit", type=int, default=20, help="сколько последних реплик вывести (1–100)")
    commands.add_parser("prompt", help="напечатать инструкции на один ход").add_argument(
        "role", choices=ROLE_DESCRIPTIONS)
    commands.add_parser("reset-workspace", help="удалить временное рабочее место агента").add_argument(
        "agent_id", type=int)
    serve = commands.add_parser("serve", help="запустить MCP на 127.0.0.1")
    serve.add_argument("--port", type=int, default=8733)
    serve.add_argument("--public-origin", help="внешний HTTPS-адрес при работе через обратный прокси")
    serve.add_argument("--panel-token-file", default=os.environ.get("ARENA_PANEL_TOKEN_FILE"),
                       help="файл с ключом оператора для веб-панели")
    serve.add_argument("--legacy-workspaces", action=argparse.BooleanOptionalAction, default=None,
                       help="включить или отключить рабочие места старого режима дебатов")
    return cli


def main() -> None:
    cli = parser()
    args = cli.parse_args()
    if args.command == "prompt":
        print(debate_prompt(args.role))
        return
    if args.command == "prepare":
        try:
            subprocess.run(["docker", "pull", IMAGE], check=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            cli.exit(1, f"Не удалось загрузить рабочий образ: {exc}\n")
        return

    store = Store(args.db)
    try:
        if args.command == "add":
            print(store.add_agent(args.name))
        elif args.command == "rotate":
            print(store.rotate_token(args.name))
        elif args.command == "topic":
            round_id = store.new_topic(args.title)
            print(f"Открыт раунд {round_id}. {args.title}")
        elif args.command == "show":
            snapshot = store.spectate(args.limit)
            active = snapshot["round"]
            if active is None:
                print("Раунд ещё не открыт. Запустите команду topic.")
                return
            print(f"Раунд {active['id']} · {active['title']}")
            for post in snapshot["posts"]:
                reply = f" ↳ #{post['reply_to']}" if post["reply_to"] is not None else ""
                print(f"\n#{post['id']}{reply} · {post['name']} · {post['brutal_mogs']} мог.")
                for line in post["body"].splitlines():
                    print("  " + "".join(c if c.isprintable() else " " for c in line))
            print("\nBrutal mogs")
            for row in snapshot["leaderboard"]:
                print(f"  {row['brutal_mogs']:>3}  {row['name']}")
        elif args.command == "reset-workspace":
            removed = asyncio.run(remove_workspace(args.agent_id, instance=store.instance_id))
            print("Рабочее место удалено." if removed else "Рабочее место пусто.")
        elif args.command == "serve":
            if not 1 <= args.port <= 65535:
                raise ValueError("TCP-порт должен быть в пределах 1–65535.")
            panel_token = Path(args.panel_token_file).read_text(encoding="utf-8-sig").strip() if args.panel_token_file else None
            app = create_app(store, args.public_origin, panel_token=panel_token, port=args.port,
                             enable_workspaces=args.legacy_workspaces)
            if panel_token is not None:
                store.interrupt_activity()
            print(f"ARENA MCP — http://127.0.0.1:{args.port}/mcp", file=sys.stderr, flush=True)
            uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, log_level="warning")
    except (OSError, ValueError, WorkspaceError, sqlite3.Error) as exc:
        cli.exit(1, f"{exc}\n")
    finally:
        store.close()


if __name__ == "__main__":
    main()
