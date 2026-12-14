"""Model Context Protocol (MCP) server over stdio for a System on an Agent.

The server speaks newline-delimited JSON-RPC 2.0 on stdin/stdout, as the
MCP stdio transport requires. It has no third-party dependencies and opens
no network sockets: everything runs in-process against one ``System``.

Tools exposed (all backed by the real planner, memory, skills, and bus):

- ``plan_goal``        plan a goal with the rule-based planner, without running it
- ``run_goal``         plan and run a goal on the bus, returning the run report
- ``memory_remember``  store a fact in long-term memory
- ``memory_recall``    look up facts in long-term memory
- ``list_skills``      list the skill library
- ``run_skill``        run one named skill through the bus
- ``list_connectors``  list the registered connectors

Carried-state mode (opt-in, ``MCPServer(system, carried_state=True)`` or
``soa mcp --carried-state``) keeps no state between calls: every tool also
accepts ``state``, ``caller``, ``callee``, ``call_id`` and ``parent_call_id``,
and returns ``next_state``. It adds ``define_skill`` and ``call_graph``.
"""

from __future__ import annotations

import copy
import json
import sys
from collections.abc import Callable
from typing import IO, Any

from soa import __version__
from soa.memory import Memory
from soa.skills import SkillLibrary, builtin_skills
from soa.system import System, _jsonable
from soa.types import Message

SERVER_NAME = "system-on-an-agent"
# Newest first. The handshake picks the client's version when we support it.
SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

INSTRUCTIONS = (
    "System on an Agent: a rule-based planner, memory, skills, and connectors in one agent. "
    "Goal forms the planner understands: 'echo hello', 'remember <fact>', 'recall <query>', "
    "'read <path>', 'write <text> to <path>', 'list skills', 'list connectors'. "
    "Join steps with 'then'. File paths are confined to the server's file root."
)

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


class ToolInputError(ValueError):
    """Raised when tool arguments are missing or have the wrong type."""


def _str_arg(args: dict[str, Any], key: str, *, required: bool = True, default: str = "") -> str:
    value = args.get(key, None)
    if value is None:
        if required:
            raise ToolInputError(f"missing required argument: {key}")
        return default
    if not isinstance(value, str):
        raise ToolInputError(f"argument {key} must be a string")
    return value


def _tool(
    name: str,
    title: str,
    description: str,
    properties: dict[str, Any] | None = None,
    required: list[str] | None = None,
    *,
    read_only: bool,
    destructive: bool = False,
    idempotent: bool = False,
) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties or {},
        "additionalProperties": False,
    }
    if required:
        schema["required"] = required
    return {
        "name": name,
        "title": title,
        "description": description,
        "inputSchema": schema,
        "annotations": {
            "title": title,
            "readOnlyHint": read_only,
            "destructiveHint": destructive,
            "idempotentHint": idempotent,
            "openWorldHint": False,
        },
    }


TOOLS: list[dict[str, Any]] = [
    _tool(
        "plan_goal",
        "Plan a goal",
        "Plan a goal with the System on an Agent planner and return the steps without "
        "running them.",
        {"goal": {"type": "string", "description": "The goal, e.g. 'echo hi then remember hi'."}},
        ["goal"],
        read_only=True,
        idempotent=True,
    ),
    _tool(
        "run_goal",
        "Run a goal",
        "Plan a goal and run every step on the bus (memory, skills, echo and file "
        "connectors). Returns the plan, each step result, and the output. File writes are "
        "confined to the server's file root.",
        {"goal": {"type": "string", "description": "The goal to plan and run."}},
        ["goal"],
        read_only=False,
        destructive=True,
    ),
    _tool(
        "memory_remember",
        "Remember a fact",
        "Store a fact in long-term memory.",
        {
            "fact": {"type": "string", "description": "The fact to store."},
            "tags": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional tags that recall also matches.",
            },
        },
        ["fact"],
        read_only=False,
    ),
    _tool(
        "memory_recall",
        "Recall facts",
        "Look up facts in long-term memory by case-insensitive substring. An empty query "
        "returns every fact.",
        {"query": {"type": "string", "description": "Text to search for. Optional."}},
        read_only=True,
        idempotent=True,
    ),
    _tool(
        "list_skills",
        "List skills",
        "List the skills in the skill library with their descriptions and parameters.",
        read_only=True,
        idempotent=True,
    ),
    _tool(
        "run_skill",
        "Run a skill",
        "Run one named skill through the bus. Use list_skills for names and parameters, "
        "e.g. name='echo', args={'text': 'hi'}.",
        {
            "name": {"type": "string", "description": "The skill name."},
            "args": {
                "type": "object",
                "description": "Keyword arguments for the skill.",
                "additionalProperties": True,
            },
        },
        ["name"],
        read_only=False,
        destructive=True,
    ),
    _tool(
        "list_connectors",
        "List connectors",
        "List the registered connectors and their kinds.",
        read_only=True,
        idempotent=True,
    ),
]


CARRY_PROPERTIES: dict[str, Any] = {
    "state": {
        "type": ["object", "null"],
        "description": "The state returned as next_state by the previous call. "
        "Omit or null to boot an empty system.",
    },
    "caller": {"type": "string", "description": "Who is making this call (agent name/id)."},
    "callee": {
        "type": "string",
        "description": "Who the call is aimed at. "
        "Default: tool:<name>, or skill:<name> for run_skill.",
    },
    "call_id": {
        "type": "string",
        "description": "Unique id for this call (retries with the same id are replayed). "
        "Default: the JSON-RPC request id.",
    },
    "parent_call_id": {
        "type": "string",
        "description": "call_id of the call that led to this one, to link nested calls.",
    },
}


def _carried_tools() -> list[dict[str, Any]]:
    """The default tools plus carried-state arguments, plus the carried-only tools."""
    tools = copy.deepcopy(TOOLS)
    for tool in tools:
        tool["inputSchema"]["properties"].update(copy.deepcopy(CARRY_PROPERTIES))
    tools.append(
        _tool(
            "define_skill",
            "Define a skill",
            "Define (or replace) a skill that is carried in the state. The skill's goal is a "
            "planner goal; $* in it is replaced by the text argument when the skill runs.",
            {
                "name": {"type": "string", "description": "Skill name."},
                "goal": {"type": "string", "description": "Goal the skill runs, e.g. 'echo $*'."},
                "description": {"type": "string", "description": "Optional description."},
                **copy.deepcopy(CARRY_PROPERTIES),
            },
            ["name", "goal"],
            read_only=False,
        )
    )
    tools.append(
        _tool(
            "call_graph",
            "Show the call graph",
            "Verify the carried state and return its who-called-whom call graph as edges, "
            "a table, and Mermaid (graph LR). Does not change the state.",
            {
                "format": {
                    "type": "string",
                    "enum": ["table", "mermaid", "both", "json"],
                    "description": "Output hint. Default both.",
                },
                **copy.deepcopy(CARRY_PROPERTIES),
            },
            read_only=True,
            idempotent=True,
        )
    )
    return tools


CARRIED_TOOLS: list[dict[str, Any]] = _carried_tools()


class MCPServer:
    """A minimal MCP server exposing a ``System`` as tools."""

    def __init__(self, system: System, *, carried_state: bool = False) -> None:
        self.system = system
        self.carried_state = carried_state
        self.client_name: str | None = None
        self.initialized = False
        self._handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "plan_goal": self._plan_goal,
            "run_goal": self._run_goal,
            "memory_remember": self._memory_remember,
            "memory_recall": self._memory_recall,
            "list_skills": self._list_skills,
            "run_skill": self._run_skill,
            "list_connectors": self._list_connectors,
        }

    # ------------------------------------------------------------------ tools

    def _plan_goal(self, args: dict[str, Any]) -> dict[str, Any]:
        goal = _str_arg(args, "goal")
        plan = self.system.planner.plan(goal, self.system.skills.names())
        return {
            "goal": plan.goal,
            "source": plan.source,
            "steps": [
                {"action": s.action, "args": _jsonable(s.args), "description": s.description}
                for s in plan.steps
            ],
        }

    def _run_goal(self, args: dict[str, Any]) -> dict[str, Any]:
        report = self.system.run(_str_arg(args, "goal"))
        return report.as_dict()

    def _memory_remember(self, args: dict[str, Any]) -> dict[str, Any]:
        fact = _str_arg(args, "fact")
        if not fact.strip():
            raise ToolInputError("fact must not be empty")
        tags = args.get("tags") or []
        if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
            raise ToolInputError("tags must be a list of strings")
        stored = self.system.memory.remember(fact, tags)
        return {
            "stored": stored.text,
            "tags": list(stored.tags),
            "count": len(self.system.memory.long_term),
        }

    def _memory_recall(self, args: dict[str, Any]) -> dict[str, Any]:
        query = _str_arg(args, "query", required=False)
        hits = self.system.memory.recall(query)
        return {"query": query, "facts": [{"text": f.text, "tags": list(f.tags)} for f in hits]}

    def _list_skills(self, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "skills": [
                {"name": s.name, "description": s.description, "parameters": list(s.parameters)}
                for s in self.system.skills.list()
            ]
        }

    def _run_skill(self, args: dict[str, Any]) -> dict[str, Any]:
        name = _str_arg(args, "name")
        skill_args = args.get("args") or {}
        if not isinstance(skill_args, dict):
            raise ToolInputError("args must be an object")
        if not self.system.skills.has(name):
            raise ToolInputError(f"unknown skill: {name}")
        payload = {str(k): v for k, v in skill_args.items() if k != "name"}
        result = self.system.bus.dispatch(Message("skill", "run", {"name": name, **payload}))
        return {
            "ok": result.ok,
            "data": _jsonable(result.data),
            "error": result.error,
            "action": result.action,
        }

    def _list_connectors(self, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "connectors": [{"name": c.name, "kind": c.kind} for c in self.system.connectors.list()]
        }

    def call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Run a tool and return an MCP ``CallToolResult``."""
        handler = self._handlers[name]
        try:
            data = handler(args)
        except ToolInputError as exc:
            return _tool_error(str(exc))
        except Exception as exc:  # noqa: BLE001 - report any core failure as a tool error
            return _tool_error(f"{type(exc).__name__}: {exc}")
        is_error = data.get("ok") is False
        return {
            "content": [{"type": "text", "text": json.dumps(data, indent=2)}],
            "structuredContent": data,
            "isError": is_error,
        }

    def _fresh_system(self) -> System:
        """A new System with the server's connectors/add-ons and empty in-memory storage."""
        skills = SkillLibrary()
        for skill in self.system.skills.list():
            skills.register(skill)
        for skill in builtin_skills():
            if not skills.has(skill.name):
                skills.register(skill)
        return System(
            memory=Memory(),
            skills=skills,
            connectors=self.system.connectors,
            addons=self.system.addons,
            planner=self.system.planner,
        )

    def call_tool_carried(
        self, name: str, args: dict[str, Any], rpc_id: Any = None
    ) -> dict[str, Any]:
        """Run a tool against the state carried in its arguments."""
        from soa.carried import run_carried

        session_system = self.system
        fresh = self._fresh_system()
        self.system = fresh
        try:
            data = run_carried(
                self,
                name,
                args,
                rpc_id=rpc_id,
                default_caller=self.client_name or "anonymous",
                make_system=lambda: fresh,
            )
        finally:
            self.system = session_system
        return {
            "content": [{"type": "text", "text": json.dumps(data, indent=2)}],
            "structuredContent": data,
            "isError": data.get("ok") is False,
        }

    # --------------------------------------------------------------- protocol

    def handle(self, message: Any) -> dict[str, Any] | None:
        """Handle one decoded JSON-RPC message. Returns a response or ``None``."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _error(None, INVALID_REQUEST, "invalid JSON-RPC message")
        method = message.get("method")
        msg_id = message.get("id")
        is_request = "id" in message
        if not isinstance(method, str):
            # A response to a server request (we send none) or garbage: ignore responses.
            if is_request and ("result" in message or "error" in message):
                return None
            return _error(msg_id, INVALID_REQUEST, "missing method")
        params = message.get("params") or {}
        if not isinstance(params, dict):
            if not is_request:
                return None
            return _error(msg_id, INVALID_PARAMS, "params must be an object")
        if not is_request:
            if method == "notifications/initialized":
                self.initialized = True
            return None
        try:
            result = self._dispatch(method, params, msg_id)
        except _RPCError as exc:
            return _error(msg_id, exc.code, exc.message)
        except Exception as exc:  # noqa: BLE001
            return _error(msg_id, INTERNAL_ERROR, f"{type(exc).__name__}: {exc}")
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def _dispatch(
        self, method: str, params: dict[str, Any], msg_id: Any = None
    ) -> dict[str, Any]:
        if method == "initialize":
            client = params.get("clientInfo")
            if isinstance(client, dict) and isinstance(client.get("name"), str):
                self.client_name = client["name"][:128] or None
            requested = params.get("protocolVersion")
            version = (
                requested
                if requested in SUPPORTED_PROTOCOL_VERSIONS
                else SUPPORTED_PROTOCOL_VERSIONS[0]
            )
            return {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {
                    "name": SERVER_NAME,
                    "title": "System on an Agent",
                    "version": __version__,
                },
                "instructions": INSTRUCTIONS,
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": CARRIED_TOOLS if self.carried_state else TOOLS}
        if method == "tools/call":
            name = params.get("name")
            known = set(self._handlers)
            if self.carried_state:
                known |= {"define_skill", "call_graph"}
            if not isinstance(name, str) or name not in known:
                raise _RPCError(INVALID_PARAMS, f"unknown tool: {name}")
            arguments = params.get("arguments") or {}
            if not isinstance(arguments, dict):
                raise _RPCError(INVALID_PARAMS, "arguments must be an object")
            if self.carried_state:
                return self.call_tool_carried(name, arguments, msg_id)
            return self.call_tool(name, arguments)
        raise _RPCError(METHOD_NOT_FOUND, f"method not found: {method}")

    def serve(self, stdin: IO[bytes] | None = None, stdout: IO[bytes] | None = None) -> int:
        """Serve newline-delimited JSON-RPC until stdin closes."""
        reader = stdin or sys.stdin.buffer
        writer = stdout or sys.stdout.buffer
        for raw in reader:
            line = raw.strip()
            if not line:
                continue
            try:
                message = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                response: dict[str, Any] | None = _error(None, PARSE_ERROR, "parse error")
            else:
                response = self.handle(message)
            if response is not None:
                writer.write(json.dumps(response, separators=(",", ":")).encode("utf-8") + b"\n")
                writer.flush()
        return 0


class _RPCError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _tool_error(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": True}


def serve(system: System, *, carried_state: bool = False) -> int:
    """Serve ``system`` over stdio.

    stdout carries only protocol messages, so anything else that prints
    (an add-on, say) is redirected to stderr while the server runs.
    """
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    saved = sys.stdout
    sys.stdout = sys.stderr
    try:
        return MCPServer(system, carried_state=carried_state).serve(stdin, stdout)
    finally:
        sys.stdout = saved
