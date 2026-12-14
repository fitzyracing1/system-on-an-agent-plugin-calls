"""Carried-state (stateless) mode and the who-called-whom call graph.

In the default mode the MCP server keeps one ``System`` alive for the whole
session: memory lives in the process. In carried-state mode (opt-in with
``soa mcp --carried-state``) the server keeps nothing between tool calls.
Each tool call may carry the whole memory / working-memory / skills state in a
``state`` argument and gets the next state back in its result, the same way
agent-call-system carries its state in one tool call's arguments and return
value. The caller passes ``next_state`` into the next call.

Every carried call may also name who made it (``caller``), who it was aimed at
(``callee``, default: the tool, or ``skill:<name>`` for ``run_skill``), its
``call_id`` and a ``parent_call_id``. These build up a call graph inside the
carried state: edges ``caller -> callee`` with counts, first/last seq and
ok/error counts, plus ``parent callee -> child caller`` edges that link nested
calls across agents. The graph is part of the sealed body, so the sha256
digest (vendored from agent-call-system) catches edits to it.
"""

from __future__ import annotations

import copy
from typing import Any

from soa.memory import Fact
from soa.skills import Skill
from soa.vendor.agent_call_digest import canonical, digest, seal

STATE_FORMAT = "soa-calls-state/1"
BOOT = "boot"

LIMITS = {
    "facts": 512,
    "working_keys": 256,
    "skills": 128,
    "edges": 1024,
    "calls": 1024,
    "replay_entries": 32,
    "name_chars": 128,
    "state_bytes": 1024 * 1024,
}

CARRY_KEYS = ("state", "caller", "callee", "call_id", "parent_call_id")



class CarriedError(Exception):
    """A carried call was refused. ``code`` is machine-readable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def boot_body() -> dict[str, Any]:
    return {
        "format": STATE_FORMAT,
        "seq": 0,
        "facts": [],
        "working": {},
        "skills": {},
        "graph": {"edges": [], "calls": []},
        "log": [],
    }


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_name(v: Any) -> bool:
    return isinstance(v, str) and 0 < len(v) <= LIMITS["name_chars"]


def _json_ok(v: Any) -> bool:
    try:
        canonical(v)
    except (TypeError, ValueError):
        return False
    return True


def validate_body(body: Any) -> str | None:
    """Return an error string if body is not a well-formed carried state body."""
    import re

    skill_name = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
    keys = {"format", "seq", "facts", "working", "skills", "graph", "log"}
    if not isinstance(body, dict):
        return "state body must be an object"
    if set(body) != keys:
        return "state body has missing or unknown fields"
    if body["format"] != STATE_FORMAT:
        return f"unsupported state format: {body['format']!r}"
    if not _is_int(body["seq"]) or body["seq"] < 0:
        return "state seq must be a non-negative integer"
    facts = body["facts"]
    if not isinstance(facts, list) or len(facts) > LIMITS["facts"]:
        return "state facts must be a list within limits"
    for f in facts:
        if not (
            isinstance(f, dict)
            and set(f) == {"text", "tags"}
            and isinstance(f["text"], str)
            and isinstance(f["tags"], list)
            and all(isinstance(t, str) for t in f["tags"])
        ):
            return "malformed fact in state"
    working = body["working"]
    if not isinstance(working, dict) or len(working) > LIMITS["working_keys"]:
        return "state working memory must be an object within limits"
    if not _json_ok(working):
        return "state working memory must be JSON"
    skills = body["skills"]
    if not isinstance(skills, dict) or len(skills) > LIMITS["skills"]:
        return "state skills must be an object within limits"
    for name, skill in skills.items():
        if not (isinstance(name, str) and skill_name.match(name)):
            return "malformed skill name in state"
        if not (
            isinstance(skill, dict)
            and set(skill) == {"description", "goal"}
            and isinstance(skill["description"], str)
            and isinstance(skill["goal"], str)
        ):
            return "malformed skill in state"
    graph = body["graph"]
    if not (isinstance(graph, dict) and set(graph) == {"edges", "calls"}):
        return "malformed call graph in state"
    edges, calls = graph["edges"], graph["calls"]
    if not isinstance(edges, list) or len(edges) > LIMITS["edges"]:
        return "call graph edges must be a list within limits"
    for e in edges:
        if not (
            isinstance(e, dict)
            and set(e)
            == {"caller", "callee", "kind", "count", "ok", "error", "first_seq", "last_seq"}
            and _is_name(e["caller"])
            and _is_name(e["callee"])
            and e["kind"] in ("call", "nested")
            and all(_is_int(e[k]) and e[k] >= 0 for k in ("count", "ok", "error"))
            and _is_int(e["first_seq"])
            and _is_int(e["last_seq"])
        ):
            return "malformed call graph edge in state"
    if not isinstance(calls, list) or len(calls) > LIMITS["calls"]:
        return "call graph calls must be a list within limits"
    for c in calls:
        if not (
            isinstance(c, dict)
            and set(c) == {"call_id", "parent_call_id", "caller", "callee", "tool", "seq", "ok"}
            and isinstance(c["call_id"], str)
            and (c["parent_call_id"] is None or isinstance(c["parent_call_id"], str))
            and _is_name(c["caller"])
            and _is_name(c["callee"])
            and isinstance(c["tool"], str)
            and _is_int(c["seq"])
            and isinstance(c["ok"], bool)
        ):
            return "malformed call record in state"
    log = body["log"]
    if not isinstance(log, list) or len(log) > LIMITS["replay_entries"]:
        return "state log must be a list within limits"
    for entry in log:
        if not (
            isinstance(entry, dict)
            and set(entry) == {"call_id", "request", "input", "body", "seq", "result", "ok"}
            and all(isinstance(entry[k], str) for k in ("call_id", "request", "input"))
            and _is_int(entry["seq"])
            and isinstance(entry["result"], dict)
            and isinstance(entry["ok"], bool)
            and isinstance(entry["body"], dict)
            and "log" not in entry["body"]
        ):
            return "malformed replay entry in state"
    if len(canonical(body).encode("utf-8")) > LIMITS["state_bytes"]:
        return "state too large"
    return None


def open_state(state: Any) -> tuple[dict[str, Any], str]:
    """Verify and unpack a carried state. ``None`` means boot."""
    if state is None:
        return boot_body(), BOOT
    if not isinstance(state, dict) or "digest" not in state:
        raise CarriedError("bad_state", "state must be null (boot) or a state object with a digest")
    given = state["digest"]
    body = {k: v for k, v in state.items() if k != "digest"}
    try:
        matches = isinstance(given, str) and digest(body) == given
    except (TypeError, ValueError):
        matches = False
    if not matches:
        raise CarriedError(
            "tampered_state", "state digest mismatch: the carried state was changed or corrupted"
        )
    err = validate_body(body)
    if err:
        raise CarriedError("bad_state", err)
    return body, given


def verify_state(state: Any) -> dict[str, Any]:
    """Open a carried state (or a tool result holding ``next_state``)."""
    if isinstance(state, dict) and "next_state" in state and "digest" not in state:
        state = state["next_state"]
    body, _ = open_state(state)
    return body


# ------------------------------------------------------- system <-> state


def load_system(system: Any, body: dict[str, Any]) -> None:
    """Replace the system's memory and carried skills with the state's."""
    lt = system.memory.long_term
    lt._facts = [Fact(text=f["text"], tags=tuple(f["tags"])) for f in body["facts"]]
    system.memory.working.clear()
    for k, v in body["working"].items():
        system.memory.working.set(k, copy.deepcopy(v))
    for name, spec in body["skills"].items():
        if not system.skills.has(name):
            system.skills.register(_carried_skill(system, name, spec))


def _carried_skill(system: Any, name: str, spec: dict[str, str]) -> Skill:
    goal = spec["goal"]

    def handler(text: str = "", **_: Any) -> str:
        report = system.run(goal.replace("$*", text))
        if not report.ok:
            errors = [r.error for r in report.results if r.error]
            raise RuntimeError(errors[-1] if errors else f"skill {name} failed")
        return report.output

    return Skill(name, spec["description"], handler, ("text",))


def save_system(system: Any, body: dict[str, Any]) -> None:
    body["facts"] = [
        {"text": f.text, "tags": list(f.tags)} for f in system.memory.long_term.all_facts()
    ]
    body["working"] = copy.deepcopy(system.memory.working.items())


# ----------------------------------------------------------------- graph


def _add_edge(
    graph: dict[str, Any], caller: str, callee: str, kind: str, seq: int, ok: bool
) -> None:
    edge = None
    for e in graph["edges"]:
        if e["caller"] == caller and e["callee"] == callee and e["kind"] == kind:
            edge = e
            break
    if edge is None:
        if len(graph["edges"]) >= LIMITS["edges"]:
            return
        edge = {
            "caller": caller,
            "callee": callee,
            "kind": kind,
            "count": 0,
            "ok": 0,
            "error": 0,
            "first_seq": seq,
            "last_seq": seq,
        }
        graph["edges"].append(edge)
    edge["count"] += 1
    edge["ok" if ok else "error"] += 1
    edge["last_seq"] = seq


def record_call(
    body: dict[str, Any],
    *,
    call_id: str,
    parent_call_id: str | None,
    caller: str,
    callee: str,
    tool: str,
    ok: bool,
    inner: list[tuple[str, bool]] | None = None,
) -> None:
    graph = body["graph"]
    seq = body["seq"]
    _add_edge(graph, caller, callee, "call", seq, ok)
    if parent_call_id is not None:
        for c in reversed(graph["calls"]):
            if c["call_id"] == parent_call_id:
                _add_edge(graph, c["callee"], caller, "nested", seq, ok)
                break
    for target, target_ok in inner or []:
        _add_edge(graph, callee, target, "nested", seq, target_ok)
    graph["calls"].append(
        {
            "call_id": call_id,
            "parent_call_id": parent_call_id,
            "caller": caller,
            "callee": callee,
            "tool": tool,
            "seq": seq,
            "ok": ok,
        }
    )
    graph["calls"] = graph["calls"][-LIMITS["calls"] :]


def graph_rows(body: dict[str, Any]) -> list[dict[str, Any]]:
    return sorted(body["graph"]["edges"], key=lambda e: (e["caller"], e["callee"], e["kind"]))


def format_table(body: dict[str, Any]) -> str:
    rows = graph_rows(body)
    header = ["caller", "callee", "kind", "count", "ok", "error", "first_seq", "last_seq"]
    table = [header] + [[str(r[h]) for h in header] for r in rows]
    widths = [max(len(row[i]) for row in table) for i in range(len(header))]
    lines = [
        "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip() for row in table
    ]
    lines.insert(1, "  ".join("-" * w for w in widths))
    if not rows:
        lines.append("(no calls recorded)")
    return "\n".join(lines)


def format_mermaid(body: dict[str, Any]) -> str:
    ids: dict[str, str] = {}
    rows = graph_rows(body)

    def mid(name: str) -> str:
        if name not in ids:
            ids[name] = f"n{len(ids)}"
        return ids[name]

    for r in rows:
        mid(r["caller"])
        mid(r["callee"])
    lines = ["graph LR"]
    for name, nid in ids.items():
        label = name.replace('"', "#quot;")
        lines.append(f'  {nid}["{label}"]')
    for r in rows:
        label = f'{r["count"]} call' + ("s" if r["count"] != 1 else "")
        if r["error"]:
            label += f', {r["error"]} error' + ("s" if r["error"] != 1 else "")
        arrow = "-->" if r["kind"] == "call" else "-.->"
        lines.append(f'  {ids[r["caller"]]} {arrow}|"{label}"| {ids[r["callee"]]}')
    return "\n".join(lines)


def render_graph(body: dict[str, Any], fmt: str = "both") -> str:
    if fmt == "table":
        return format_table(body)
    if fmt == "mermaid":
        return format_mermaid(body)
    fence = "`" * 3
    return format_table(body) + "\n\n" + fence + "mermaid\n" + format_mermaid(body) + "\n" + fence


# ------------------------------------------------------------- arguments


def opt_name(args: dict[str, Any], key: str) -> str | None:
    v = args.get(key)
    if v is None:
        return None
    if isinstance(v, int) and not isinstance(v, bool):
        v = str(v)
    if not _is_name(v):
        raise CarriedError(
            "bad_arguments", f"{key} must be a non-empty string of at most 128 chars"
        )
    return v


def default_callee(tool: str, args: dict[str, Any]) -> str:
    if tool == "run_skill" and isinstance(args.get("name"), str) and args["name"].strip():
        return f"skill:{args['name'].strip().lower()}"[: LIMITS["name_chars"]]
    return f"tool:{tool}"


def inner_targets(tool: str, args: dict[str, Any], data: dict[str, Any]) -> list[tuple[str, bool]]:
    """Skills a goal dispatched, so run_goal shows tool -> skill edges too."""
    if tool != "run_goal":
        return []
    out: list[tuple[str, bool]] = []
    for step, res in zip(data.get("steps") or [], data.get("results") or [], strict=False):
        action = str(step.get("action", ""))
        if action in ("skill.run", "skill.call"):
            name = (step.get("args") or {}).get("name")
            if isinstance(name, str) and name.strip():
                out.append((f"skill:{name.strip().lower()}", bool(res.get("ok"))))
    return out


def next_call_template(call_id: str, next_state: dict[str, Any]) -> dict[str, Any]:
    return {"call_id": f"{call_id}+next", "state": next_state}


# ------------------------------------------------------------- the call

CARRIED_ONLY_TOOLS = ("define_skill", "call_graph")


def _fail(
    call_id: str | None,
    code: str,
    message: str,
    *,
    state: dict[str, Any] | None = None,
    seq: int | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": False,
        "error": message,
        "error_code": code,
        "call_id": call_id,
        "replayed": False,
        "seq": seq,
        "next_state": state,
    }
    if state is not None and call_id is not None:
        out["next_call"] = next_call_template(call_id, state)
    return out


def run_carried(
    server: Any,
    tool: str,
    args: dict[str, Any],
    *,
    rpc_id: Any = None,
    default_caller: str = "anonymous",
    make_system: Any = None,
) -> dict[str, Any]:
    """Run one tool call against the state it carries; return result + next_state.

    ``server`` is the MCPServer (for its tool handlers). ``make_system`` builds a
    fresh System for this call, so nothing survives between calls in the process.
    """
    call_id: str | None = None
    try:
        tool_args = {k: v for k, v in args.items() if k not in CARRY_KEYS}
        call_id = opt_name(args, "call_id")
        if call_id is None and rpc_id is not None and not isinstance(rpc_id, bool):
            call_id = opt_name({"call_id": rpc_id}, "call_id")
        if call_id is None:
            raise CarriedError("bad_arguments", "call_id is required (or send a JSON-RPC id)")
        caller = opt_name(args, "caller") or default_caller
        callee = opt_name(args, "callee") or default_callee(tool, tool_args)
        parent = opt_name(args, "parent_call_id")
        body, input_digest = open_state(args.get("state"))
    except CarriedError as exc:
        return _fail(call_id, exc.code, exc.message)

    meta = {"caller": caller, "callee": callee, "parent_call_id": parent}
    current = seal(body)

    # call_graph only reads: it verifies the state and reports, without advancing it.
    if tool == "call_graph":
        fmt = tool_args.get("format", "both")
        if set(tool_args) - {"format"} or fmt not in ("table", "mermaid", "both", "json"):
            return _fail(
                call_id,
                "bad_arguments",
                "call_graph takes format table|mermaid|both|json",
                         state=current, seq=body["seq"])
        return {
            "ok": True,
            "call_id": call_id,
            "seq": body["seq"],
            "edges": graph_rows(body),
            "calls": copy.deepcopy(body["graph"]["calls"]),
            "table": format_table(body),
            "mermaid": format_mermaid(body),
            "next_state": current,
        }

    request = digest({"tool": tool, "args": tool_args, **meta})
    for i, entry in enumerate(body["log"]):
        if entry["call_id"] != call_id:
            continue
        produced = copy.deepcopy(entry["body"])
        produced["log"] = copy.deepcopy(body["log"][: i + 1])
        if digest(produced) == input_digest:
            if entry["request"] == request:
                res = copy.deepcopy(entry["result"])
                res.update(
                    ok=entry["ok"],
                    call_id=call_id,
                    replayed=True,
                    seq=entry["seq"],
                    next_state=current,
                    next_call=next_call_template(call_id, current),
                    **meta,
                )
                return res
            return _fail(
                call_id,
                "call_id_reused",
                f"call_id {call_id!r} was already used for this state with different arguments",
                state=current,
                seq=body["seq"],
            )
        return _fail(
            call_id,
            "stale_replay",
            f"call_id {call_id!r} belongs to an earlier or different state; "
            "refusing to replay or rewind",
            state=current,
            seq=body["seq"],
        )

    system = make_system()
    load_system(system, body)
    work = copy.deepcopy(body)
    ok = True
    error_code = None
    inner: list[tuple[str, bool]] = []
    if tool == "define_skill":
        data, ok, error_code = _define_skill(system, work, tool_args)
    else:
        outcome = server.call_tool(tool, tool_args)
        if "structuredContent" in outcome:
            data = outcome["structuredContent"]
        else:
            data = {"error": outcome["content"][0]["text"]}
        ok = not outcome.get("isError", False)
        if not ok:
            error_code = "tool_error"
        inner = inner_targets(tool, tool_args, data)

    save_system(system, work)
    work["seq"] = body["seq"] + 1
    record_call(
        work,
        call_id=call_id,
        parent_call_id=parent,
        caller=caller,
        callee=callee,
        tool=tool,
        ok=ok,
        inner=inner,
    )
    result = copy.deepcopy(data)
    result_ok = ok
    ns_body = work
    err = validate_body(work)
    if err:
        # e.g. limits exceeded: keep the input state, but still count the call.
        ns_body = copy.deepcopy(body)
        ns_body["seq"] = work["seq"]
        ns_body["graph"] = work["graph"]
        result = {"error": f"call refused: {err}"}
        result_ok, error_code = False, "state_limit"
    logged = {k: copy.deepcopy(v) for k, v in result.items()}
    # The produced body without its log. Replay rebuilds the produced state as
    # this body plus the log up to and including this entry, then compares digests,
    # so the entry never has to contain a digest of the state that contains it.
    produced_body = {k: copy.deepcopy(v) for k, v in ns_body.items() if k != "log"}
    log = list(body["log"]) + [
        {
            "call_id": call_id,
            "request": request,
            "input": input_digest,
            "body": produced_body,
            "seq": ns_body["seq"],
            "result": logged,
            "ok": result_ok,
        }
    ]
    ns_body["log"] = log[-LIMITS["replay_entries"] :]
    ns = seal(ns_body)
    out = copy.deepcopy(result)
    out.update(
        ok=result_ok,
        error_code=error_code if not result_ok else None,
        call_id=call_id,
        replayed=False,
        seq=ns_body["seq"],
        state_in=input_digest,
        next_state=ns,
        next_call=next_call_template(call_id, ns),
        **meta,
    )
    return out


def _define_skill(
    system: Any, work: dict[str, Any], args: dict[str, Any]
) -> tuple[dict[str, Any], bool, str | None]:
    import re

    name = args.get("name")
    goal = args.get("goal")
    desc = args.get("description", "")
    if not (isinstance(name, str) and re.match(r"^[A-Za-z0-9_.-]{1,64}$", name)):
        return (
            {"error": "name must be 1-64 letters, digits, '_', '.' or '-'"},
            False,
            "bad_arguments",
        )
    if not (isinstance(goal, str) and goal.strip()) or not isinstance(desc, str):
        return {"error": "goal must be a non-empty string"}, False, "bad_arguments"
    key = name.strip().lower()
    if system.skills.has(key) and key not in work["skills"]:
        return {"error": f"cannot redefine built-in skill: {key}"}, False, "tool_error"
    if key not in work["skills"] and len(work["skills"]) >= LIMITS["skills"]:
        return {"error": "too many skills"}, False, "tool_error"
    work["skills"][key] = {"description": desc or f"Runs: {goal}", "goal": goal}
    return {"defined": key, "goal": goal, "skills": sorted(work["skills"])}, True, None
