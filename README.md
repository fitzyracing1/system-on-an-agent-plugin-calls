# System on an Agent: plugin edition

<!-- mcp-name: io.github.fitzyracing1/system-on-an-agent-plugin -->

> This is the **plugin / MCP-server edition** of [System on an Agent](https://github.com/fitzyracing1/system-on-an-agent). It carries the full history of that repository plus a stdio MCP server, a Cursor plugin manifest, and MCP Registry metadata, so it can be submitted to the xAI plugin marketplace.

A system on a chip puts a CPU, memory, I/O, and a bus on one piece of silicon. A **system on an agent** puts the same parts into one agent:

| System on a Chip | System on an Agent |
| --- | --- |
| CPU | Planner (the processor) |
| Memory | Memory and skills (storage) |
| I/O | Connectors (input and output) |
| On-chip bus | Bus / router |

The core is only those four parts. Optional add-ons plug in later through a manifest and hook interface, without changing the core.

```mermaid
flowchart TB
  subgraph chip["System on a Chip"]
    direction LR
    c_cpu["CPU"]
    c_mem["Memory"]
    c_io["I/O"]
    c_bus["On-chip bus"]
  end
  subgraph agent["System on an Agent"]
    direction LR
    a_cpu["Planner<br/>processor"]
    a_mem["Memory + Skills<br/>storage"]
    a_io["Connectors<br/>input / output"]
    a_bus["Bus / Router"]
  end
  c_cpu -.-> a_cpu
  c_mem -.-> a_mem
  c_io -.-> a_io
  c_bus -.-> a_bus
```

## Core

- **Planner.** Takes a goal, builds a plan, and runs it step by step. The default planner is deterministic and rule-based; no language model is required. An optional `LLMProvider` interface can be attached later. If the model fails to return a valid plan, the rule-based planner is the fallback.
- **Memory and skills.** Working memory holds short-lived values for the current run. Long-term memory stores facts (optionally persisted as JSON). The skill library is a set of reusable named procedures the planner can run.
- **Connectors.** A pluggable I/O surface. This repository ships a local file connector and an echo (mock) connector.
- **Bus / router.** Routes messages between the planner, memory, skills, and connectors, and fires add-on hooks around each step.

## Quickstart

Requires Python 3.10 or newer.

```bash
python -m pip install -e ".[dev]"
soa skills list
soa connectors list
soa run "echo hello from system on an agent"
pytest
```

`soa run` prints the goal, the plan, and the output. Add `--json` for a machine-readable report. Built-in goal forms include:

- `echo hello` / `say hello` — send text through the echo connector
- `remember the sky is blue` — store a fact
- `recall sky` — look up facts
- `read path/to/file` and `write hello to path/to/file` — file connector
- `list skills` / `list connectors`
- Join steps with `then`: `echo hi then remember hi was said`

## Use as an MCP server

`soa mcp` (or `system-on-an-agent mcp`) serves the system over the Model Context Protocol on stdio. The server is built into the package: it needs no extra dependencies and opens no network sockets.

| Tool | What it does |
| --- | --- |
| `plan_goal` | Plan a goal with the rule-based planner and return the steps without running them. |
| `run_goal` | Plan and run a goal on the bus; returns the plan, each step result, and the output. |
| `memory_remember` | Store a fact (with optional tags) in long-term memory. |
| `memory_recall` | Look up facts by substring; an empty query returns all facts. |
| `list_skills` | List the skill library with descriptions and parameters. |
| `run_skill` | Run one named skill through the bus, e.g. `echo` with `{"text": "hi"}`. |
| `list_connectors` | List the registered connectors (`echo`, `file`). |

Options go before `mcp`:

- `--file-root DIR` confines the file connector to `DIR` (default: the working directory). Paths that escape it fail.
- `--memory-file PATH` persists long-term memory as JSON at `PATH` (default: in memory for the session).
- `--addon PATH` loads an optional add-on, as with `soa run`.

### Connect it to an MCP client

Run it straight from GitHub with [uv](https://docs.astral.sh/uv/):

```json
{
  "mcpServers": {
    "system-on-an-agent": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/fitzyracing1/system-on-an-agent-plugin",
        "system-on-an-agent",
        "mcp"
      ]
    }
  }
}
```

Or install it into a Python 3.10+ environment and point the client at the script:

```bash
python -m pip install "git+https://github.com/fitzyracing1/system-on-an-agent-plugin"
```

```json
{
  "mcpServers": {
    "system-on-an-agent": {
      "command": "system-on-an-agent",
      "args": ["--file-root", "/path/to/workdir", "--memory-file", "/path/to/memory.json", "mcp"]
    }
  }
}
```

This repository is also a Cursor plugin: [`.cursor-plugin/plugin.json`](.cursor-plugin/plugin.json) points at [`mcp.json`](mcp.json), the [skill](skills/system-on-an-agent/SKILL.md), and the [logo](assets/logo.svg). [`server.json`](server.json) describes the server in the [MCP Registry](https://github.com/modelcontextprotocol/registry) format.

### Test it locally

```bash
python -m pip install -e ".[dev]"   # adds pytest, ruff, and the official MCP Python SDK
ruff check src tests
pytest                              # tests/test_mcp_client.py starts the server and calls every tool
```

## Submitting to the xAI marketplace

The [Submit a plugin](https://x.ai/bot/marketplace/submit-a-plugin) form lists plugins for Grok Bot, Cursor, and Grok (coming soon). It takes an MCP server URL or a **public GitHub repository**, which this repository is (submit this plugin repository, not the upstream one). The form does not publish a manifest spec, so this repo follows the Cursor plugin format (`.cursor-plugin/plugin.json` + `mcp.json`) and MCP Registry `server.json` conventions. That is an assumption to confirm during review.

Done in the repo:

- [x] Working stdio MCP server with seven tools, tested through the official MCP client
- [x] Cursor plugin manifest, `mcp.json`, skill, and a square logo (`assets/logo.svg`, `assets/logo.png`)
- [x] `server.json` for the MCP Registry
- [x] MIT license, no secrets or required environment variables

Needs a person:

- [ ] **First and last name** of the submitter
- [ ] **Work email.** The form asks for a work email, so a personal Gmail may not pass review.
- [ ] **Organization name** and a unique lowercase **organization handle** (no spaces)
- [ ] **Website URL** (optional), e.g. `https://fitzyracing1.github.io/system-on-an-agent/`
- [ ] **Logotype URL**: a 1:1 SVG or PNG with a background plate. `https://raw.githubusercontent.com/fitzyracing1/system-on-an-agent-plugin/main/assets/logo.png`
- [ ] Pick where to be listed: **Grok Bot**, **Cursor**, and/or **Grok** (coming soon)
- [ ] **MCP Server URL or Public GitHub Repository**: `https://github.com/fitzyracing1/system-on-an-agent-plugin`
- [ ] **Brief description** and **testing instructions** (for example: add the `mcp.json` entry above, call `list_skills`, then `run_goal` with `echo hello then remember hello was said`)
- [ ] Test the plugin locally and in-app, then tick the box confirming it works
- [ ] Read and accept the [Publisher Terms](https://cursor.com/marketplace-publisher-terms)
- [ ] Optional: publish `system-on-an-agent` to PyPI and then `server.json` to the MCP Registry (`mcp-publisher`), which needs PyPI and GitHub sign-in

## Optional add-ons

Add-ons are **not** part of the core. They load from a Python file or a directory (containing `soa_addon.py` or `addon.py`) and declare a manifest plus the hooks they implement:

- `before_plan(plan, context)`
- `after_plan(plan, report, context)`
- `before_step(step, context)`
- `after_step(step, result, context)`
- `on_error(step, error, context)`

```bash
soa --addon path/to/addon.py run "echo hello"
```

The module must expose an `Addon` class, a `create_addon()` factory, or an `addon` instance. See [docs/addons.md](docs/addons.md) for the interface and for reserved future add-ons (heatgate and the Lex loop), which are documented only as placeholders and are not implemented here.

## License

MIT. Copyright (c) 2026 Joshua Almeida.

## Carried-state mode and the call graph (this copy)

This is a separate copy of [system-on-an-agent-plugin](https://github.com/fitzyracing1/system-on-an-agent-plugin) that adds an opt-in **stateless** mode, in the style of [agent-call-system](https://github.com/fitzyracing1/agent-call-system), plus a **who-called-whom call graph**. The default mode is unchanged: `soa mcp` still keeps one system for the session, and the seven original tools and their schemas are the same.

### Stateless, carried-state mode

Start the server with the flag after `mcp`:

```bash
soa mcp --carried-state
```

In this mode the server keeps nothing between tool calls. Each call can carry the whole memory, working-memory and skills state in a `state` argument, and the result comes back with `next_state` (and a `next_call` template). Pass that `next_state` as `state` in the next call, even to a different server process. Leave `state` out, or send `null`, to boot an empty system.

```json
{"name": "memory_remember", "arguments": {"fact": "sky is blue", "caller": "planner-bot", "callee": "memory-bot", "call_id": "c1", "state": null}}
```

Every tool accepts these extra arguments in carried mode:

| Argument | Meaning |
| --- | --- |
| `state` | The `next_state` from the previous call, or `null` to boot. |
| `caller` | The agent making the call. Defaults to the MCP client's `clientInfo.name`, or `anonymous`. |
| `callee` | Who the call is aimed at. Defaults to `tool:<name>`, or `skill:<name>` for `run_skill`. |
| `call_id` | Unique id for the call, used for replay. Defaults to the JSON-RPC request id. |
| `parent_call_id` | The `call_id` of the call that led to this one, which links nested calls. |

Two tools exist only in carried mode:

- `define_skill` (`name`, `goal`, optional `description`) defines a skill that travels inside the state. The goal is a planner goal, and `$*` is replaced by the skill's `text` argument. Run it with `run_skill` or with `run <name>` in a goal.
- `call_graph` (`format`: `table`, `mermaid`, `both` or `json`) verifies the state and returns its call graph. It does not change the state.

The carried state is sealed with the sha256 digest from agent-call-system (vendored in `src/soa/vendor/agent_call_digest.py`, from c7ce1b8). The digest covers memory, skills, the call graph and the replay log. If a state was edited, the call fails with `error_code: "tampered_state"` and returns no state. A state that is sealed correctly but malformed fails with `bad_state`.

Retries work like agent-call-system:

- If you retry the latest call with the state it produced and the same arguments, you get the saved answer back (`replayed: true`) and nothing runs again.
- If you resend the original input state, the call runs again. It is deterministic, so it returns the same `next_state`.
- Reusing a `call_id` with different arguments gives `call_id_reused`. Re-sending an old `call_id` against a newer state gives `stale_replay`, so an old call can't roll the system back.

Limits: the file connector still reads and writes the server's `--file-root` on disk, so files are not carried. In carried mode `--memory-file` is ignored, because memory travels in the state. Skills defined by Python add-ons are server configuration and are loaded on every call, but they are not stored in the state.

### Who-called-whom call graph

Each carried call adds an edge `caller -> callee`. When `parent_call_id` names an earlier call, a nested edge links that call's callee to this call's caller. When `run_goal` runs a skill, a nested edge links `tool:run_goal` to `skill:<name>`. Each edge records `count`, `ok`, `error`, `first_seq` and `last_seq`. The state also keeps the last 1024 call records.

Print the graph from a saved state (a state file, a tool result containing `next_state`, or `-` for stdin):

```bash
soa call-graph state.json                    # table plus Mermaid
soa call-graph state.json --format mermaid   # graph LR only
soa call-graph state.json --format json
```

Sample output after six calls from three agents:

```
caller             callee              kind    count  ok  error  first_seq  last_seq
-----------------  ------------------  ------  -----  --  -----  ---------  --------
planner-bot        memory-bot          call    1      1   0      1          1
planner-bot        tool:define_skill   call    1      1   0      2          2
review-bot         skill:nope          call    1      0   1      6          6
review-bot         tool:run_goal       call    1      1   0      5          5
tool:define_skill  writer-bot          nested  1      1   0      3          3
tool:run_goal      skill:echo          nested  1      1   0      5          5
writer-bot         skill:greet         call    1      1   0      3          3
writer-bot         tool:memory_recall  call    1      1   0      4          4
```

```mermaid
graph LR
  n0["planner-bot"]
  n1["memory-bot"]
  n2["tool:define_skill"]
  n3["review-bot"]
  n4["skill:nope"]
  n5["tool:run_goal"]
  n6["writer-bot"]
  n7["skill:echo"]
  n8["skill:greet"]
  n9["tool:memory_recall"]
  n0 -->|"1 call"| n1
  n0 -->|"1 call"| n2
  n3 -->|"1 call, 1 error"| n4
  n3 -->|"1 call"| n5
  n2 -.->|"1 call"| n6
  n5 -.->|"1 call"| n7
  n6 -->|"1 call"| n8
  n6 -->|"1 call"| n9
```

Solid arrows are direct calls and dotted arrows are nested links. The graph only sees calls that go through this server in carried mode and say who made them. It does not see calls between agents elsewhere.
