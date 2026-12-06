from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import signal

from .checkpoint import CheckpointError, Journal, Paused
from collections.abc import Callable

from .acceptance import TaskContract
from .bootstrap import create_session
from .repl import ChatREPL


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run a transparent local coding agent")
    parser.add_argument("task", nargs="?", help="Programming task; omit to start interactive chat")
    parser.add_argument("--workspace", default="workspace", help="Directory the agent may access")
    parser.add_argument("--max-steps", type=int, default=20, help="Maximum model turns")
    parser.add_argument(
        "--memory",
        choices=("off", "trace", "full"),
        default="full",
        help="Memory mode: disabled, L0 trace only, or hierarchical retrieval",
    )
    parser.add_argument("--contract", type=Path, help="Caller-owned task contract JSON for a positional task")
    commands = parser.add_mutually_exclusive_group()
    commands.add_argument('--checkpoint', metavar='ID', help='Run a durable task. Ctrl-C pauses at a model-step boundary')
    commands.add_argument('--resume', metavar='ID', help='Continue a durable task under its saved contract and budget')
    commands.add_argument('--cancel-checkpoint', metavar='ID', help='Close a stopped task after reviewing its effects')
    commands.add_argument('--inspect-checkpoint', metavar='ID', help='Show durable status without loading a provider')
    commands.add_argument('--prune-checkpoint', metavar='ID', help='Preview removal of one terminal checkpoint')
    parser.add_argument('--apply', action='store_true', help='Apply the explicitly scoped terminal checkpoint prune')
    parser.add_argument("--memory-db", help="Optional SQLite memory database path")
    parser.add_argument(
        "--interface",
        choices=("choose", "terminal", "web"),
        default="choose",
        help="Interactive interface when task is omitted (default: choose at startup)",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Web UI host")
    parser.add_argument("--port", type=int, default=8765, help="Web UI port")
    from .ui import add_studio_options
    add_studio_options(parser)
    return parser


def choose_interface(
    input_fn: Callable[[str], str] = input,
    output: Callable[[str], None] = print,
) -> str:
    output("Choose an interface:")
    output("  1. Terminal chat")
    output("  2. Web UI")
    while True:
        try:
            choice = input_fn("Select [1/2, default 1]: ").strip().casefold()
        except (EOFError, KeyboardInterrupt):
            output("Using terminal chat.")
            return "terminal"
        if choice in {"", "1", "terminal", "t"}:
            return "terminal"
        if choice in {"2", "web", "w"}:
            return "web"
        output("Please enter 1 for terminal chat or 2 for Web UI.")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(
            encoding="utf-8", errors="replace", line_buffering=True, write_through=True
        )
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(
            encoding="utf-8", errors="replace", line_buffering=True, write_through=True
        )
    args = build_parser().parse_args()
    if args.task is not None and args.interface == "web":
        build_parser().error("a positional task cannot be combined with --interface web")
    if args.apply and not args.prune_checkpoint:
        build_parser().error('--apply requires --prune-checkpoint')
    if args.checkpoint and not args.task:
        build_parser().error('--checkpoint requires a positional task')
    if (args.resume or args.inspect_checkpoint or args.prune_checkpoint or args.cancel_checkpoint) and (args.task or args.contract or args.interface=='web'):
        build_parser().error('checkpoint operations take their task and contract from the checkpoint')
    if args.inspect_checkpoint or args.prune_checkpoint or args.cancel_checkpoint:
        journal = Journal(args.workspace, args.inspect_checkpoint or args.prune_checkpoint or args.cancel_checkpoint)
        try:
            if args.cancel_checkpoint:
                info = journal.cancel()
            else:
                info = journal.inspect() if args.inspect_checkpoint else journal.prune(args.apply)
            print(json.dumps(info, indent=2))
        except CheckpointError as exc:
            build_parser().exit(1, str(exc)+'\n')
        return
    contract = None
    if args.contract:
        if not args.task:
            build_parser().error("--contract requires a positional task")
        try:
            contract = TaskContract(**json.loads(args.contract.read_text(encoding="utf-8")))
        except (OSError, TypeError, ValueError) as exc:
            build_parser().error(f"invalid contract: {exc}")
    interface = args.interface
    if args.task is None and not args.resume and interface == "choose":
        interface = choose_interface()
    session = create_session(
        args.workspace,
        args.max_steps,
        args.memory,
        args.memory_db,
        **({'checkpointed': True} if args.resume or args.checkpoint or interface == "web" else {}),
    )
    if args.task is None and not args.resume:
        if interface == "web":
            from .ui import serve_configured

            raise SystemExit(serve_configured(session, args))
        raise SystemExit(ChatREPL(session).run())
    if args.resume or args.checkpoint:
        previous = signal.signal(signal.SIGINT, lambda *_: session.request_pause())
        try:
            result = session.resume(args.resume) if args.resume else session.send(args.task, contract=contract, checkpoint_id=args.checkpoint)
        except Paused as exc:
            print(f'Paused checkpoint {exc}')
            raise SystemExit(3)
        except CheckpointError as exc:
            build_parser().exit(1, str(exc)+'\n')
        finally:
            signal.signal(signal.SIGINT, previous)
    else:
        result = session.send(args.task, contract=contract)
    print(result.answer)
    if result.failed:
        raise SystemExit(1)
    raise SystemExit(2 if result.stopped_by_limit else 0)


if __name__ == "__main__":
    main()
