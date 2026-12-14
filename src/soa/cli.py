"""Command-line interface for a System on an Agent."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from soa import __version__
from soa.addons.loader import AddonError, AddonLoader
from soa.memory import LongTermMemory, Memory
from soa.system import System


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="soa",
        description=(
            "System on an Agent: run a goal through the planner, memory, skills, and connectors."
        ),
    )
    parser.add_argument("--version", action="version", version=f"soa {__version__}")
    parser.add_argument(
        "--addon",
        action="append",
        default=[],
        metavar="PATH",
        help="Load an optional add-on from a Python file or directory.",
    )
    parser.add_argument(
        "--file-root",
        default=None,
        metavar="DIR",
        help="Root directory for the local file connector (default: current directory).",
    )
    parser.add_argument(
        "--memory-file",
        default=None,
        metavar="PATH",
        help="Persist long-term memory as JSON at PATH (default: in memory only).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run_cmd = sub.add_parser("run", help="Plan and run a goal.")
    run_cmd.add_argument("goal", help="The goal to plan and execute.")
    run_cmd.add_argument(
        "--json",
        action="store_true",
        help="Print the run report as JSON.",
    )

    skills_cmd = sub.add_parser("skills", help="Inspect the skill library.")
    skills_sub = skills_cmd.add_subparsers(dest="skills_command", required=True)
    skills_sub.add_parser("list", help="List registered skills.")

    connectors_cmd = sub.add_parser("connectors", help="Inspect connectors.")
    connectors_sub = connectors_cmd.add_subparsers(dest="connectors_command", required=True)
    connectors_sub.add_parser("list", help="List registered connectors.")

    mcp_cmd = sub.add_parser(
        "mcp",
        help="Serve the system as a Model Context Protocol (MCP) server over stdio.",
    )
    mcp_cmd.add_argument(
        "--carried-state",
        action="store_true",
        help=(
            "Stateless mode: keep nothing between calls; each tool call carries the "
            "memory/skills state in and gets next_state back, and records a call graph."
        ),
    )

    graph_cmd = sub.add_parser(
        "call-graph",
        help="Print the who-called-whom call graph stored in a carried state (JSON file or '-').",
    )
    graph_cmd.add_argument(
        "state", help="Carried state JSON file, a tool result with next_state, or '-'."
    )
    graph_cmd.add_argument(
        "--format",
        choices=("both", "table", "mermaid", "json"),
        default="both",
        help="Output format (default: table plus Mermaid).",
    )

    return parser


def _system_from_args(args: argparse.Namespace) -> System:
    addons = AddonLoader()
    for path in args.addon:
        addons.load_from_path(path)
    file_root = Path(args.file_root) if args.file_root else Path.cwd()
    memory = Memory(long_term=LongTermMemory(args.memory_file)) if args.memory_file else None
    return System(addons=addons, file_root=file_root, memory=memory)


def _print_run(report, *, as_json: bool, out) -> int:
    if as_json:
        json.dump(report.as_dict(), out, indent=2)
        out.write("\n")
        return 0 if report.ok else 1
    out.write(f"goal: {report.goal}\n")
    out.write(f"plan: {len(report.plan.steps)} step")
    out.write("s" if len(report.plan.steps) != 1 else "")
    out.write(f" ({report.plan.source})\n")
    for index, step in enumerate(report.plan.steps, start=1):
        out.write(f"  {index}. {step.description or step.action}\n")
    out.write(f"ok: {str(report.ok).lower()}\n")
    if report.output:
        out.write(f"output: {report.output}\n")
    elif not report.ok:
        errors = [r.error for r in report.results if r.error]
        if errors:
            out.write(f"error: {errors[-1]}\n")
    return 0 if report.ok else 1


def main(argv: Sequence[str] | None = None, out=None, err=None) -> int:
    out = out or sys.stdout
    err = err or sys.stderr
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
        system = _system_from_args(args)
    except AddonError as exc:
        err.write(f"soa: {exc}\n")
        return 2
    except SystemExit as exc:  # argparse --help / --version / usage
        return int(exc.code or 0)

    if args.command == "mcp":
        from soa.mcp_server import serve

        return serve(system, carried_state=args.carried_state)
    if args.command == "call-graph":
        from soa.carried import CarriedError, graph_rows, render_graph, verify_state

        try:
            raw = sys.stdin.read() if args.state == "-" else Path(args.state).read_text("utf-8")
            body = verify_state(json.loads(raw))
        except (OSError, json.JSONDecodeError, CarriedError) as exc:
            msg = exc.message if isinstance(exc, CarriedError) else str(exc)
            err.write(f"soa: {msg}\n")
            return 1
        if args.format == "json":
            json.dump({"edges": graph_rows(body), "calls": body["graph"]["calls"]}, out, indent=2)
            out.write("\n")
        else:
            out.write(render_graph(body, args.format) + "\n")
        return 0
    if args.command == "run":
        report = system.run(args.goal)
        return _print_run(report, as_json=args.json, out=out)
    if args.command == "skills" and args.skills_command == "list":
        for skill in system.skills.list():
            out.write(f"{skill.name}: {skill.description}\n")
        return 0
    if args.command == "connectors" and args.connectors_command == "list":
        for connector in system.connectors.list():
            out.write(f"{connector.name} ({connector.kind})\n")
        return 0
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
