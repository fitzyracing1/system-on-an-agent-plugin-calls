"""Carried-state (stateless) mode and the who-called-whom call graph."""

from __future__ import annotations

import copy
import io
import json
import os
import subprocess
import sys
from pathlib import Path

from soa.carried import digest, seal
from soa.cli import main
from soa.mcp_server import TOOLS, MCPServer
from soa.system import System

ROOT = Path(__file__).resolve().parent.parent
FENCE = "`" * 3


def carried_server() -> MCPServer:
    return MCPServer(System(), carried_state=True)


def call(server: MCPServer, name: str, args: dict, rpc_id: int = 1) -> dict:
    return server.handle(
        {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": args},
        }
    )["result"]


def data(result: dict) -> dict:
    return result["structuredContent"]


def tools(server: MCPServer) -> list[dict]:
    return server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]


CHAIN = [
    ("memory_remember", {"fact": "sky is blue", "caller": "planner-bot", "callee": "memory-bot",
                         "call_id": "c1"}),
    ("define_skill", {"name": "greet", "goal": "echo hello $*", "caller": "planner-bot",
                      "call_id": "c2"}),
    ("run_skill", {"name": "greet", "args": {"text": "joshua"}, "caller": "writer-bot",
                   "call_id": "c3", "parent_call_id": "c2"}),
    ("memory_recall", {"query": "sky", "caller": "writer-bot", "call_id": "c4"}),
    ("run_goal", {"goal": "run echo hi then recall sky", "caller": "review-bot", "call_id": "c5"}),
    ("run_skill", {"name": "nope", "caller": "review-bot", "call_id": "c6"}),
]


def chain() -> tuple[MCPServer, dict]:
    s = carried_server()
    st = None
    for i, (name, args) in enumerate(CHAIN, start=10):
        st = data(call(s, name, {**args, "state": st}, i))["next_state"]
    return s, st


def edges(state: dict) -> dict[tuple[str, str, str], dict]:
    return {(e["caller"], e["callee"], e["kind"]): e for e in state["graph"]["edges"]}


# ------------------------------------------------------------ default mode


def test_default_mode_tools_unchanged():
    listed = tools(MCPServer(System()))
    assert listed == TOOLS
    assert [t["name"] for t in listed] == [
        "plan_goal", "run_goal", "memory_remember", "memory_recall",
        "list_skills", "run_skill", "list_connectors",
    ]
    for t in listed:
        assert not {"state", "caller", "callee", "call_id", "parent_call_id"} & set(
            t["inputSchema"]["properties"]
        )


def test_default_mode_is_stateful_and_has_no_carried_tools():
    s = MCPServer(System())
    call(s, "memory_remember", {"fact": "kept in process"})
    assert data(call(s, "memory_recall", {}))["facts"] == [{"text": "kept in process", "tags": []}]
    for name in ("call_graph", "define_skill"):
        r = s.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                      "params": {"name": name, "arguments": {}}})
        assert r["error"]["code"] == -32602


def test_default_mode_stdio_listing_matches_tools():
    lines = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                    "clientInfo": {"name": "t", "version": "0"}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    out = io.BytesIO()
    stdin = io.BytesIO(b"".join(json.dumps(m).encode() + b"\n" for m in lines))
    MCPServer(System()).serve(stdin, out)
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert replies[1]["result"]["tools"] == TOOLS


# ---------------------------------------------------------- carried mode


def test_carried_mode_lists_tools_with_carry_arguments():
    listed = tools(carried_server())
    names = [t["name"] for t in listed]
    assert names[:7] == [t["name"] for t in TOOLS]
    assert names[7:] == ["define_skill", "call_graph"]
    for t in listed:
        assert {"state", "caller", "callee", "call_id", "parent_call_id"} <= set(
            t["inputSchema"]["properties"]
        )


def test_carried_state_round_trip_memory_and_skills():
    _, st = chain()
    assert [f["text"] for f in st["facts"]] == ["sky is blue"]
    assert st["skills"]["greet"]["goal"] == "echo hello $*"
    assert st["seq"] == 6
    body = {k: v for k, v in st.items() if k != "digest"}
    assert digest(body) == st["digest"]
    # A brand-new server continues from the carried state alone.
    fresh = carried_server()
    r = data(call(fresh, "memory_recall", {"state": st, "call_id": "c7"}))
    assert r["facts"] == [{"text": "sky is blue", "tags": []}]
    r = data(call(fresh, "run_skill", {"name": "greet", "args": {"text": "again"},
                                      "state": r["next_state"], "call_id": "c8"}))
    assert r["data"] == "hello again"
    listed = data(call(fresh, "list_skills", {"state": r["next_state"]}))["skills"]
    assert "greet" in [s["name"] for s in listed]


def test_server_keeps_nothing_between_carried_calls():
    s = carried_server()
    r = data(call(s, "memory_remember", {"fact": "only in state", "call_id": "a"}))
    assert r["stored"] == "only in state"
    # Next call without state boots empty: the server did not keep the fact.
    r2 = data(call(s, "memory_recall", {"call_id": "b"}))
    assert r2["facts"] == []
    assert s.system.memory.long_term.all_facts() == []


def test_separate_server_instances_continue_the_chain():
    first = data(call(carried_server(), "memory_remember", {"fact": "f1", "call_id": "a"}))
    st = first["next_state"]
    r = data(call(carried_server(), "memory_remember", {"fact": "f2", "state": st, "call_id": "b"}))
    assert r["count"] == 2


def test_call_graph_edges_counts_and_nesting():
    _, st = chain()
    e = edges(st)
    assert e[("planner-bot", "memory-bot", "call")]["count"] == 1
    assert e[("writer-bot", "skill:greet", "call")]["ok"] == 1
    nope = e[("review-bot", "skill:nope", "call")]
    assert (nope["count"], nope["ok"], nope["error"], nope["first_seq"], nope["last_seq"]) == (
        1, 0, 1, 6, 6)
    # parent_call_id links the parent's callee to the child's caller
    assert ("tool:define_skill", "writer-bot", "nested") in e
    # a goal that runs a skill shows tool -> skill
    assert ("tool:run_goal", "skill:echo", "nested") in e
    assert [c["call_id"] for c in st["graph"]["calls"]] == ["c1", "c2", "c3", "c4", "c5", "c6"]
    assert st["graph"]["calls"][2]["parent_call_id"] == "c2"


def test_repeated_calls_accumulate_counts():
    s = carried_server()
    st = None
    for i in range(3):
        st = data(call(s, "list_skills", {"state": st, "caller": "a", "call_id": f"k{i}"}))[
            "next_state"]
    edge = edges(st)[("a", "tool:list_skills", "call")]
    assert (edge["count"], edge["first_seq"], edge["last_seq"]) == (3, 1, 3)


def test_default_caller_is_mcp_client_name():
    s = carried_server()
    s.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                         "clientInfo": {"name": "cursor", "version": "1"}}})
    st = data(call(s, "list_connectors", {}))["next_state"]
    assert ("cursor", "tool:list_connectors", "call") in edges(st)


def test_call_id_defaults_to_json_rpc_id():
    r = data(call(carried_server(), "list_skills", {}, rpc_id=42))
    assert r["call_id"] == "42"


def test_tampered_state_is_rejected():
    _, st = chain()

    def add_fact(b):
        b["facts"].append({"text": "forged", "tags": []})

    def bump_edge(b):
        b["graph"]["edges"][0]["count"] = 99

    def change_skill(b):
        b["skills"]["greet"] = {"description": "x", "goal": "echo pwned"}

    for mutate in (add_fact, bump_edge, change_skill):
        bad = copy.deepcopy(st)
        mutate(bad)
        res = call(carried_server(), "memory_recall", {"state": bad, "call_id": "t"})
        assert res["isError"] is True
        assert data(res)["error_code"] == "tampered_state"
        assert data(res)["next_state"] is None
    bad = copy.deepcopy(st)
    bad["digest"] = "0" * 64
    g = data(call(carried_server(), "call_graph", {"state": bad}))
    assert g["error_code"] == "tampered_state"


def test_resealed_but_malformed_state_is_rejected():
    _, st = chain()
    body = {k: v for k, v in st.items() if k != "digest"}
    body["graph"]["edges"][0]["kind"] = "weird"
    res = data(call(carried_server(), "memory_recall", {"state": seal(body)}))
    assert res["error_code"] == "bad_state"


def test_stale_and_replayed_calls():
    s, st = chain()
    before = copy.deepcopy(st)
    r = data(call(s, "memory_recall", {"query": "sky", "caller": "writer-bot", "call_id": "c4",
                                      "state": st}))
    # c4 is in the log but the state has moved on: stale, refused, state unchanged
    assert r["error_code"] == "stale_replay"
    assert r["next_state"] == before
    # Retry of the latest call with the state it produced: replayed.
    r = data(call(s, "run_skill", {"name": "nope", "caller": "review-bot", "call_id": "c6",
                                  "state": st}))
    assert r["replayed"] is True
    assert r["error"] == "unknown skill: nope"
    assert r["next_state"] == before
    assert r["seq"] == 6


def test_replay_of_successful_call_and_call_id_reuse():
    s = carried_server()
    first = data(call(s, "memory_remember", {"fact": "once", "call_id": "r1"}))
    again = data(call(s, "memory_remember", {"fact": "once", "call_id": "r1",
                                            "state": first["next_state"]}))
    assert again["replayed"] is True
    assert again["next_state"] == first["next_state"]
    assert [f["text"] for f in again["next_state"]["facts"]] == ["once"]
    reused = data(call(s, "memory_remember", {"fact": "twice", "call_id": "r1",
                                             "state": first["next_state"]}))
    assert reused["error_code"] == "call_id_reused"


def test_retry_with_original_input_reruns_deterministically():
    s = carried_server()
    a = data(call(s, "memory_remember", {"fact": "x", "call_id": "d1"}))
    b = data(call(s, "memory_remember", {"fact": "x", "call_id": "d1"}))
    assert a["next_state"] == b["next_state"]


def test_call_graph_tool_does_not_change_state():
    _, st = chain()
    g = data(call(carried_server(), "call_graph", {"state": st}))
    assert g["next_state"] == st
    assert g["mermaid"].startswith("graph LR\n")
    assert "caller" in g["table"]
    assert len(g["edges"]) == len(st["graph"]["edges"])


def test_bad_carry_arguments():
    s = carried_server()
    assert data(call(s, "list_skills", {"caller": ""}))["error_code"] == "bad_arguments"
    assert data(call(s, "list_skills", {"state": "nope"}))["error_code"] == "bad_state"


def test_define_skill_refuses_builtin_names():
    r = data(call(carried_server(), "define_skill", {"name": "echo", "goal": "echo x"}))
    assert r["ok"] is False
    assert r["next_state"]["skills"] == {}


# --------------------------------------------------------------------- CLI


def run_cli(*args: str, stdin: str = "") -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
    return subprocess.run([sys.executable, "-m", "soa", *args], input=stdin, capture_output=True,
                          text=True, env=env, cwd=ROOT)


def test_cli_call_graph_table_and_mermaid(tmp_path: Path):
    _, st = chain()
    path = tmp_path / "state.json"
    path.write_text(json.dumps(st))
    res = run_cli("call-graph", str(path))
    assert res.returncode == 0, res.stderr
    assert "planner-bot" in res.stdout
    assert FENCE + "mermaid\ngraph LR" in res.stdout
    res = run_cli("call-graph", "-", "--format", "mermaid", stdin=json.dumps({"next_state": st}))
    assert res.returncode == 0
    assert res.stdout.startswith("graph LR\n")
    assert '-.->|"1 call"|' in res.stdout
    res = run_cli("call-graph", str(path), "--format", "json")
    assert json.loads(res.stdout)["edges"]


def test_cli_call_graph_rejects_tampered_state(tmp_path: Path):
    _, st = chain()
    st["seq"] = st["seq"] + 1
    path = tmp_path / "state.json"
    path.write_text(json.dumps(st))
    res = run_cli("call-graph", str(path))
    assert res.returncode == 1
    assert "digest mismatch" in res.stderr


def test_cli_carried_state_flag():
    stdin = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n"
    res = run_cli("mcp", "--carried-state", stdin=stdin)
    names = [t["name"] for t in json.loads(res.stdout)["result"]["tools"]]
    assert "call_graph" in names
    res = run_cli("mcp", stdin=stdin)
    names = [t["name"] for t in json.loads(res.stdout)["result"]["tools"]]
    assert "call_graph" not in names


def test_main_call_graph_in_process(tmp_path: Path):
    _, st = chain()
    path = tmp_path / "s.json"
    path.write_text(json.dumps(st))
    out, err = io.StringIO(), io.StringIO()
    assert main(["call-graph", str(path), "--format", "table"], out=out, err=err) == 0
    assert out.getvalue().startswith("caller")
