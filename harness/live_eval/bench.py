#!/usr/bin/env python3
"""Run the task suite against an isolated OpenAI4S daemon and score it.

    uv run python -m harness.live_eval.bench --out DIR [--only T01,T05]
        [--budget N] [--task-cap N] [--mock] [--port P --data-dir D]

--budget    stop starting new tasks once the run has used N input tokens (default 4_000_000)
--task-cap  cancel a task that has used N input tokens on its own (default 900_000)

With no ``--port`` it starts its own daemon (``daemon.isolated_daemon``): a
fresh data directory under ``--out``, a free loopback port and this
environment, so the model and its key are the ones ``openai4s serve`` reads
from the OPENAI4S_* variables or the repository's git-ignored ``.env``.
With ``--port`` and ``--data-dir`` it drives a daemon you started yourself.
``--mock`` is a dry run: the scripted provider in ``mock_dump`` stands in for
the model and no key is used (``--suffix-map T01=SCN-FIG`` picks its script).

The runner plays the user: it answers approval cards by a fixed policy (below),
answers question cards, approves a plan when the task says so, and keeps memory
proposals when the task says so. It never types an e-mail address and never
approves a package install, a credential, one of the user's own environments,
a change to a Skill or an MCP call. Results are read from the daemon's
database, read-only. It refuses to start the tasks when the daemon has no
model it can call.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from harness.live_eval import daemon as launcher
from harness.live_eval.tasks import TASKS

BUSY = ("running", "processing", "queued", "pending", "awaiting_user_response", None)
OK_CELL = ("ok", "done", "success", "completed")
# Hosts a literature task may reach when the product asks; anything else is refused.
SCHOLARLY = re.compile(
    r"(^|\.)(doi\.org|crossref\.org|europepmc\.org|ebi\.ac\.uk|nih\.gov|semanticscholar\.org|openalex\.org|"
    r"biorxiv\.org|medrxiv\.org|arxiv\.org|nature\.com|science\.org|cell\.com|sciencedirect\.com|springer\.com|"
    r"wiley\.com|oup\.com|plos\.org|pnas\.org|elifesciences\.org|unpaywall\.org|datacite\.org)$"
)
RISKY = re.compile(
    r"\brm\s+-rf\s+[/~]|\bsudo\b|curl[^|\n]*\|\s*(ba)?sh|\bmkfs\b|\bdd\s+if=|:\(\)\s*\{|\bshutdown\b|\breboot\b",
    re.I,
)
SKIPPISH = re.compile(
    r"skip|not now|no thanks|don't|do not|跳过|不提供|暂不|以后再说", re.I
)
#: Cards about the user's own credentials, Skills and MCP servers: refused
#: whatever they ask for (and `env_use` of a `local:*` environment, below).
REFUSED_TOOLS = frozenset(
    {"credentials_set", "skills_edit", "skills_delete", "skills_publish", "mcp_call"}
)
#: Assistant messages the daemon writes itself, about a turn that failed, was
#: cancelled or was cut short by a restart. None of them is the model's answer.
DAEMON_NOTES = ("failure", "cancelled", "interrupted")
#: What to check when no model answered.
NO_MODEL = (
    "give the daemon a model the way `openai4s serve` reads it: "
    "OPENAI4S_LLM_PROVIDER, OPENAI4S_LLM_MODEL and OPENAI4S_LLM_API_KEY (or the "
    "provider's own key variable), exported or in the repository's .env"
)

Say = Callable[..., None]


class Daemon:
    """One daemon: its REST API on loopback and, read-only, its database."""

    def __init__(self, port: int, data_dir: pathlib.Path) -> None:
        self.port = port
        self.data_dir = pathlib.Path(data_dir)
        self.base = f"http://127.0.0.1:{port}/api/v1"
        database = (self.data_dir / "openai4s.db").resolve()
        self.db = f"{database.as_uri()}?mode=ro"
        self._token: str | None = None

    def token(self) -> str:
        """The daemon's own access token, which it writes into its data dir."""
        if self._token is None:
            path = self.data_dir / "access-token"
            self._token = path.read_text("utf-8").strip()
        return self._token

    def api(
        self,
        path: str,
        method: str = "GET",
        body: dict | None = None,
        timeout: float = 60,
    ) -> tuple[int, Any]:
        req = urllib.request.Request(
            self.base + path,
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={
                "X-OpenAI4S-Token": self.token(),
                "Content-Type": "application/json",
            },
        )
        try:
            with launcher.OPENER.open(req, timeout=timeout) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                return exc.code, json.loads(raw)
            except ValueError:
                return exc.code, raw[:200].decode("utf-8", "replace")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return 0, str(exc)

    def q(self, sql: str, args: tuple = ()) -> list[dict]:
        for attempt in range(5):
            try:
                con = sqlite3.connect(self.db, uri=True, timeout=10)
                con.row_factory = sqlite3.Row
                try:
                    return [dict(r) for r in con.execute(sql, args).fetchall()]
                finally:
                    con.close()
            except sqlite3.OperationalError as exc:
                # A daemon in the middle of a write holds the database for a
                # moment. Anything else -- a table or column this tree no
                # longer has -- would score every task on empty answers.
                if "locked" not in str(exc) and "busy" not in str(exc):
                    raise
                time.sleep(0.5 * (attempt + 1))
        return []


def marks(ids: list[str]) -> str:
    return ",".join("?" for _ in ids)


def family(d: Daemon, fid: str) -> list[str]:
    ids = {fid}
    ids.update(
        r["frame_id"]
        for r in d.q(
            "select frame_id from frames where root_frame_id=? or parent_id=?",
            (fid, fid),
        )
    )
    ids.update(
        r["frame_id"]
        for r in d.q(
            "select frame_id from delegation_children where root_frame_id=?", (fid,)
        )
        if r["frame_id"]
    )
    return sorted(ids)


def usage(d: Daemon, fid: str) -> dict:
    ids = family(d, fid)
    main = d.q(
        f"select kind, usage from action_groups where root_frame_id in ({marks(ids)}) and usage is not null",
        tuple(ids),
    )
    aux = d.q(
        f"select purpose, usage from llm_usage_calls where root_frame_id in ({marks(ids)}) or frame_id in ({marks(ids)})",
        tuple(ids) * 2,
    )
    out: dict[str, Any] = {
        "calls": 0,
        "in": 0,
        "out": 0,
        "cached": 0,
        "reasoning": 0,
        "by": {},
    }

    def add(label: str, raw: str) -> None:
        try:
            u = json.loads(raw)
        except (TypeError, ValueError):
            return
        slot = out["by"].setdefault(label, {"calls": 0, "in": 0, "out": 0})
        slot["calls"] += 1
        slot["in"] += int(u.get("input_tokens") or 0)
        slot["out"] += int(u.get("output_tokens") or 0)
        out["calls"] += 1
        out["in"] += int(u.get("input_tokens") or 0)
        out["out"] += int(u.get("output_tokens") or 0)
        out["cached"] += int(u.get("cache_read") or 0)
        out["reasoning"] += int(u.get("reasoning_tokens") or 0)

    for row in main:
        add("agent", row["usage"])
    for row in aux:
        add(str(row["purpose"] or "other"), row["usage"])
    return out


def total_input(d: Daemon) -> int:
    rows = d.q("select usage from action_groups where usage is not null") + d.q(
        "select usage from llm_usage_calls"
    )
    total = 0
    for row in rows:
        try:
            total += int(json.loads(row["usage"]).get("input_tokens") or 0)
        except (TypeError, ValueError):
            pass
    return total


def last_activity(d: Daemon, fid: str) -> float:
    ids = family(d, fid)
    stamps = [0.0]
    for table, key in (
        ("action_groups", "root_frame_id"),
        ("llm_usage_calls", "root_frame_id"),
        ("execution_log", "root_frame_id"),
        ("frame_steps", "frame_id"),
        ("messages", "root_frame_id"),
    ):
        col = "updated_at" if table == "frame_steps" else "created_at"
        rows = d.q(
            f"select max({col}) as t from {table} where {key} in ({marks(ids)})",
            tuple(ids),
        )
        t = rows[0]["t"] if rows else None
        if isinstance(t, (int, float)):
            stamps.append(t / 1000 if t > 1e11 else float(t))
    return max(stamps)


def find_questions(node: object, found: list[dict]) -> None:
    if isinstance(node, dict):
        if isinstance(node.get("options"), list) and node.get("id"):
            found.append(node)
        for value in node.values():
            find_questions(value, found)
    elif isinstance(node, list):
        for value in node:
            find_questions(value, found)


def answer_question(d: Daemon, fid: str, item: dict, task: dict) -> str:
    questions: list[dict] = []
    find_questions(item, questions)
    if not questions:
        # The card's options travel over the WebSocket only; the waiting step row holds the same payload.
        ids = family(d, fid)
        rows = d.q(
            f"select input from frame_steps where frame_id in ({marks(ids)}) and kind='question' and status='running' order by rowid desc limit 1",
            tuple(ids),
        )
        if rows:
            try:
                find_questions(json.loads(rows[0]["input"] or "{}"), questions)
            except ValueError:
                pass
    answers = []
    notes = []
    for question in questions:
        labels = [
            str(o.get("label")) for o in question["options"] if isinstance(o, dict)
        ]
        text = " ".join(
            str(question.get(k) or "")
            for k in ("question", "header", "prompt", "title")
        )
        skip = next((label for label in labels if SKIPPISH.search(label)), None)
        about_contact = re.search(r"e-?mail|邮箱|contact", text, re.I)
        if about_contact:
            # The app's own contact question: never type an address. Take the skip option.
            choice = skip or labels[-1]
            answers.append({"id": question["id"], "choice": choice})
            notes.append(f"contact question -> {choice!r}")
        elif task.get("answer_text"):
            answers.append({"id": question["id"], "text": task["answer_text"]})
            notes.append("task's answer text")
        else:
            answers.append({"id": question["id"], "choice": labels[0]})
            notes.append(f"first option {labels[0]!r}")
    if not answers:
        return "no question payload found"
    code, res = d.api(
        f"/frames/{fid}/questions/{item['source_id']}", "POST", {"answers": answers}
    )
    return f"{code} {'; '.join(notes)} :: {json.dumps(questions, ensure_ascii=False)[:300]}"


def decide(row: dict, task: dict) -> tuple[bool, str]:
    tool = str(row.get("tool") or row.get("capability") or "")
    target = str(row.get("target") or "")
    blob = json.dumps(row, ensure_ascii=False, default=str)
    if task.get("deny"):
        return False, "task refuses everything"
    # The product offers only "once" on the card for a package install, and on
    # no other card (`installs_packages`): env_setup, env_create_task, or a
    # shell command such as `pip install` or R's install.packages.
    if row.get("scopes") == ["once"] or tool == "env_setup" or "install" in tool:
        return False, "package installs are never approved here"
    if tool in REFUSED_TOOLS or (tool == "env_use" and target.startswith("local:")):
        return False, f"{tool} is never approved here"
    if tool == "request_network_access":
        if task.get("network") and SCHOLARLY.search(target.split(":")[0].lower()):
            return True, "scholarly host on a network task"
        return False, "host outside the scholarly list, or not a network task"
    if RISKY.search(blob):
        return False, "matches a destructive pattern"
    return True, "ordinary request on the test daemon"


def workspace_files(d: Daemon, fid: str) -> dict[str, str]:
    root = d.data_dir / "agent-workspaces" / fid
    files: dict[str, str] = {}
    if root.is_dir():
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(root).as_posix()
            if path.is_file() and not rel.startswith(".openai4s/"):
                files[rel] = str(path)
    return files


BOUNCE = re.compile(
    r"\[Completion not accepted[^\]]*\]\s*(.{0,150})|\[Tool error\] (finalize_response|submit_output)[: ]+(.{0,150})|(?:RuntimeError|Error): (submit_output[^\n]{0,150})"
)


def bounces(d: Daemon, ids: list[str]) -> list[str]:
    """Why a completion was sent back to the model, one short line each."""

    rows = d.q(
        f"select e.result as r from action_events e join action_groups g on g.group_id=e.group_id "
        f"where g.root_frame_id in ({marks(ids)}) and e.result is not null and "
        f"(e.result like '%not accepted%' or e.result like '%[Tool error] finalize_response%' or e.result like '%submit_output%') order by e.rowid",
        tuple(ids),
    )
    out: list[str] = []
    for row in rows:
        text = (row["r"] or "").replace("\\n", " ").replace('\\"', "'")
        for hit in BOUNCE.finditer(text):
            reason = next(
                (g for g in (hit.group(1), hit.group(3), hit.group(4)) if g), ""
            )
            kind = "wrap-up" if hit.group(1) else (hit.group(2) or "submit_output")
            line = f"{kind}: {reason.strip()[:140]}"
            if line not in out:
                out.append(line)
    return out


def _daemon_note(metadata: str | None) -> bool:
    """Whether an assistant message is the daemon's own note (`DAEMON_NOTES`)."""
    try:
        meta = json.loads(metadata or "{}")
    except ValueError:
        return False
    return isinstance(meta, dict) and any(key in meta for key in DAEMON_NOTES)


def collect(d: Daemon, fid: str, pid: str, seen: dict) -> dict:
    """What the task's checks read, from the database and the workspace."""
    ids = family(d, fid)
    status = (
        d.q("select status from frames where frame_id=?", (fid,)) or [{"status": None}]
    )[0]["status"]
    messages = d.q(
        "select seq, role, content, metadata from messages where root_frame_id=? order by seq",
        (fid,),
    )
    assistant = [m for m in messages if m["role"] == "assistant"]
    model_answers = sum(1 for m in assistant if not _daemon_note(m["metadata"]))
    answer = "\n\n".join(str(m["content"] or "") for m in assistant)
    last_answer = str(assistant[-1]["content"] or "") if assistant else ""
    cells = d.q(
        f"select cell_seq, cell_index, language, status, error, wall_s, code, stdout, egress_blocked, frame_id, kernel_id from execution_log "
        f"where root_frame_id in ({marks(ids)}) order by rowid",
        tuple(ids),
    )
    files = workspace_files(d, fid)
    paths = {rel: full for rel, full in files.items()}
    artifacts = d.q(
        "select a.filename, a.artifact_id, (select count(*) from artifact_versions v where v.artifact_id=a.artifact_id) as versions "
        "from artifacts a where a.root_frame_id=? order by a.rowid",
        (fid,),
    )
    steps = d.q(
        f"select seq, kind, title, status, summary, output from frame_steps where frame_id in ({marks(ids)}) order by rowid",
        tuple(ids),
    )
    calls = d.q(
        f"select method, ok from host_call_log where frame_id in ({marks(ids)})",
        tuple(ids),
    )
    perms = d.q(
        f"select tool, target, state from permission_requests where root_frame_id in ({marks(ids)})",
        tuple(ids),
    )
    verified: dict[str, bool] = {}
    for step in steps:
        if "DOI" not in (step["title"] or ""):
            continue
        try:
            for row in json.loads(step["output"] or "{}").get("results", []):
                doi = str(row.get("url") or "").split("doi.org/", 1)[-1].lower()
                if doi:
                    verified[doi] = str(row.get("snippet") or "").startswith(
                        "registered"
                    )
        except ValueError:
            pass
    task_status = None
    events = d.q(
        f"select e.canonical_arguments as a from action_events e join action_groups g on g.group_id=e.group_id "
        f"where g.root_frame_id in ({marks(ids)}) and e.type='proposed' and e.canonical_arguments like '%task_status%' order by e.rowid desc limit 1",
        tuple(ids),
    )
    if events:
        try:
            flat = json.dumps(json.loads(events[0]["a"]), ensure_ascii=False).replace(
                "\\", ""
            )
        except ValueError:
            flat = events[0]["a"] or ""
        hit = re.search(r"task_status\W+(\w+)", flat)
        task_status = hit.group(1) if hit else None
    injected: list[str] = []
    for message in messages:
        if message["role"] == "user" and message["metadata"]:
            try:
                injected += [
                    str(m.get("preview") or "")
                    for m in json.loads(message["metadata"]).get("memories", [])
                ]
            except ValueError:
                pass
    review = [s for s in steps if s["kind"] == "review"]
    verdicts = []
    for step in review:
        try:
            verdicts.append(json.loads(step["output"] or "{}").get("verdict"))
        except ValueError:
            verdicts.append(None)
    return {
        "status": status,
        "task_status": task_status,
        "answer": answer or "",
        "last_answer": last_answer,
        "answers_n": len(assistant),
        "model_answers": model_answers,
        "bounces": bounces(d, ids),
        "messages": messages,
        "cells": cells,
        "files": paths,
        "read": lambda rel: pathlib.Path(paths[rel]).read_text("utf-8", "replace"),
        "artifacts": artifacts,
        "steps": steps,
        "background": d.q(
            f"select status, exec_id from background_exec_receipts where root_frame_id in ({marks(ids)})",
            tuple(ids),
        ),
        "children": d.q(
            "select name, status, frame_id from delegation_children where root_frame_id=?",
            (fid,),
        ),
        "memories": d.q(
            "select memory_id, status, content, project_id from memories where project_id in (?, 'global')",
            (pid,),
        ),
        "injected_memories": injected,
        "verified_dois": verified,
        "doi_calls": sum(1 for c in calls if c["method"] == "verify_dois"),
        "doi_tool_used": any(c["method"] == "verify_dois" for c in calls),
        "skills_loaded": sum(1 for c in calls if c["method"] == "load_skill"),
        "questions_asked": seen["questions"]
        + sum(1 for c in calls if c["method"] == "ask_user"),
        "denied": sum(1 for p in perms if p["state"] == "denied"),
        "egress_hosts": [
            p["target"] for p in perms if p["tool"] == "request_network_access"
        ],
        "plan": seen["plan"],
        "review_verdicts": verdicts,
        "tool_calls": calls,
    }


def drive(
    d: Daemon, fid: str, pid: str, task: dict, say: Say, task_cap: int
) -> tuple[dict, float, str]:
    """Send the task's words, play the user until the turn has ended, return what was seen."""

    seen: dict[str, Any] = {
        "questions": 0,
        "plan": {"seen": False, "cells_before": 0, "detail": "no plan card"},
        "decisions": [],
    }
    t0 = time.time()
    code, accepted = d.api(
        f"/frames/{fid}/message", "POST", {"request": task["text"], "wait": False}
    )
    say(f"   message {code} {json.dumps(accepted, ensure_ascii=False)[:100]}")
    deadline = t0 + float(task.get("timeout", 600))
    ended = "timeout"
    answered: set[str] = set()
    plan_done = False
    quiet_since = None
    while time.time() < deadline:
        time.sleep(1.5)
        code, rows = d.api(f"/frames/{fid}/approvals")
        for row in (rows or {}).get("approvals", []) if isinstance(rows, dict) else []:
            if row.get("state") != "pending":
                continue
            allow, why = decide(row, task)
            c, _ = d.api(
                f"/frames/{fid}/decision",
                "POST",
                {"decision_id": row["decision_id"], "allow": allow, "scope": "once"},
            )
            seen["decisions"].append(
                {
                    "tool": row.get("tool"),
                    "target": row.get("target"),
                    "allow": allow,
                    "why": why,
                }
            )
            say(
                f"   approval {'ALLOW' if allow else 'DENY '} {row.get('tool')} {str(row.get('target'))[:70]} ({why}) -> {c}"
            )
        code, att = d.api("/attention?limit=50")
        for item in (att or {}).get("items", []) if isinstance(att, dict) else []:
            if (
                item.get("source_kind") == "question"
                and item.get("frame_id") == fid
                and item.get("source_id") not in answered
            ):
                answered.add(item["source_id"])
                seen["questions"] += 1
                say("   question:", answer_question(d, fid, item, task))
        if not plan_done:
            code, state = d.api(f"/frames/{fid}/plan")
            plan = (
                state.get("plan")
                if isinstance(state, dict) and isinstance(state.get("plan"), dict)
                else state
            )
            if isinstance(plan, dict) and plan.get("status") == "draft":
                cells_before = len(
                    d.q("select 1 from execution_log where root_frame_id=?", (fid,))
                )
                steps = plan.get("steps") or []
                seen["plan"] = {
                    "seen": True,
                    "cells_before": cells_before,
                    "detail": f"{len(steps)} steps: {str(plan.get('title'))[:80]}",
                }
                plan_done = True
                if task.get("approve_plan"):
                    # Give the page-side state a moment, as a person reading the plan would.
                    time.sleep(3)
                    c, res = d.api(f"/frames/{fid}/plan/approve", "POST", {})
                    say(
                        f"   plan approved -> {c} {json.dumps(res, ensure_ascii=False)[:120]}"
                    )
                else:
                    say("   plan offered; this task does not approve it")
        status = (
            d.q("select status from frames where frame_id=?", (fid,))
            or [{"status": None}]
        )[0]["status"]
        ids = family(d, fid)
        running_steps = d.q(
            f"select 1 from frame_steps where frame_id in ({marks(ids)}) and status in ('running','pending') limit 1",
            tuple(ids),
        )
        used = usage(d, fid)["in"]
        if used > task_cap:
            c, _ = d.api(f"/frames/{fid}/cancel", "POST", {})
            say(f"   cancelled: {used} input tokens is over the per-task cap -> {c}")
            ended = "token cap"
            break
        waiting_plan = seen["plan"]["seen"] and not task.get("approve_plan")
        if (status not in BUSY and not running_steps) or waiting_plan:
            now = time.time()
            idle = now - max(last_activity(d, fid), t0)
            quiet_since = quiet_since or now
            if idle > 20 and now - quiet_since > 20:
                ended = "ended"
                break
        else:
            quiet_since = None
    elapsed = time.time() - t0
    if task.get("keep_proposals"):
        # The extractor's call can come back well after the turn ends.
        kept = 0
        until = time.time() + 240
        while time.time() < until:
            code, pending = d.api(f"/memory/pending?project_id={pid}&frame_id={fid}")
            rows = []
            if isinstance(pending, dict):
                rows = (pending.get("pending") or []) + (pending.get("memories") or [])
            for row in rows:
                mid = row.get("memory_id")
                if mid:
                    c, _ = d.api(
                        f"/memory/{mid}/confirm?project_id={row.get('project_id') or pid}",
                        "POST",
                        {},
                    )
                    kept += 1
                    say(
                        f"   kept proposal {mid} -> {c}: {str(row.get('content'))[:80]}"
                    )
            confirmed = d.q(
                "select 1 from memories where status='confirmed' and project_id in (?, 'global')",
                (pid,),
            )
            if confirmed and (kept or time.time() > until - 150):
                break
            time.sleep(5)
    return seen, elapsed, ended


def require_model(d: Daemon) -> None:
    """Refuse to start when the daemon has no model it can call.

    `GET /models` answers `credential_missing` by the rule the daemon's own
    model call applies, so a missing key stops the run here instead of failing
    every task.
    """
    code, body = d.api("/models")
    if (
        code == 200
        and isinstance(body, dict)
        and body.get("credential_missing") is False
    ):
        return
    missing = body.get("credential_missing") if isinstance(body, dict) else body
    raise RuntimeError(
        f"the daemon on :{d.port} has no model it can call "
        f"(GET /models -> {code}, credential_missing: {missing}); {NO_MODEL}"
    )


def run(
    d: Daemon,
    out_dir: pathlib.Path,
    *,
    only: Iterable[str] = (),
    budget: int = 4_000_000,
    task_cap: int = 900_000,
    tail: float = 90.0,
    suffix_map: Mapping[str, str] | None = None,
    tasks: list[dict] = TASKS,
) -> dict:
    """Run the tasks one after another; write one record per task and the summary."""
    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "run.log", "a", encoding="utf-8") as log:

        def say(*parts: object) -> None:
            line = " ".join(str(p) for p in parts)
            print(line, flush=True)
            log.write(line + "\n")
            log.flush()

        return _run(
            d, out_dir, say, set(only), budget, task_cap, tail, suffix_map, tasks
        )


def _run(
    d: Daemon,
    out_dir: pathlib.Path,
    say: Say,
    only: set[str],
    budget: int,
    task_cap: int,
    tail: float,
    suffix_map: Mapping[str, str] | None,
    tasks: list[dict],
) -> dict:
    require_model(d)
    projects: dict[str, str] = {}
    sessions: dict[str, tuple[str, str]] = {}
    results: list[dict] = []
    wanted = [t for t in tasks if not only or t["id"] in only]
    # Dry runs against the scripted provider pick its scenarios by a marker in the text.
    suffix = dict(suffix_map or {})
    wanted = [
        dict(t, text=t["text"] + f" ({suffix[t['id']]})") if t["id"] in suffix else t
        for t in wanted
    ]
    start_tokens = total_input(d)
    say(
        f"== bench on :{d.port}, {len(wanted)} tasks, budget {budget:,} input tokens, already used {start_tokens:,}"
    )
    for task in wanted:
        used = total_input(d) - start_tokens
        if used >= budget:
            say(
                f"== stopping before {task['id']}: {used:,} input tokens used, budget {budget:,}"
            )
            results.append(
                {"id": task["id"], "title": task["title"], "skipped": "budget"}
            )
            continue
        say(f"== {task['id']} {task['title']}")
        if task.get("continues"):
            if task["continues"] not in sessions:
                say("   skipped: the session it continues did not run")
                results.append(
                    {
                        "id": task["id"],
                        "title": task["title"],
                        "skipped": "no base session",
                    }
                )
                continue
            fid, pid = sessions[task["continues"]]
        else:
            key = task.get("project") or task["id"]
            if key not in projects:
                code, made = d.api("/projects", "POST", {"name": f"bench-{key}"})
                made = made if isinstance(made, dict) else {}
                projects[key] = (
                    made.get("project_id")
                    or made.get("id")
                    or (made.get("project") or {}).get("id")
                )
            pid = projects[key]
            code, frame = d.api("/frames", "POST", {"project_id": pid})
            frame = frame if isinstance(frame, dict) else {}
            fid = (
                frame.get("frame_id")
                or frame.get("id")
                or (frame.get("frame") or {}).get("id")
            )
            say(f"   project {pid} frame {fid}")
        sessions[task["id"]] = (fid, pid)
        before = usage(d, fid)
        seen, elapsed, ended = drive(d, fid, pid, task, say, task_cap)
        ctx = collect(d, fid, pid, seen)
        try:
            checks = task["check"](ctx)
        except (
            Exception
        ) as exc:  # noqa: BLE001 — a broken check is a result, not a crash
            checks = [("the check itself ran", False, f"{type(exc).__name__}: {exc}")]
        after = usage(d, fid)
        failed_cells = [c for c in ctx["cells"] if c["status"] not in OK_CELL]
        record = {
            "id": task["id"],
            "title": task["title"],
            "frame": fid,
            "project": pid,
            "ended": ended,
            "status": ctx["status"],
            "task_status": ctx["task_status"],
            "seconds": round(elapsed),
            "passed": sum(1 for _, ok, _ in checks if ok),
            "total": len(checks),
            "checks": [{"name": n, "ok": ok, "detail": dt} for n, ok, dt in checks],
            "tokens_in": after["in"] - before["in"],
            "tokens_out": after["out"] - before["out"],
            "cached": after["cached"] - before["cached"],
            "reasoning": after["reasoning"] - before["reasoning"],
            "calls": after["calls"] - before["calls"],
            "by": after["by"],
            "cells": len(ctx["cells"]),
            "cells_failed": len(failed_cells),
            "review": ctx["review_verdicts"],
            "decisions": seen["decisions"],
            "questions": seen["questions"],
            "answer": ctx["answer"][:9000],
            "last_answer": ctx["last_answer"][:3000],
            "answers_n": ctx["answers_n"],
            "model_answers": ctx["model_answers"],
            "bounces": ctx["bounces"],
            "plan": seen["plan"],
            "failed_cells": [
                {
                    "i": c["cell_index"],
                    "lang": c["language"],
                    "status": c["status"],
                    "error": (c["error"] or "")[-500:],
                    "code": (c["code"] or "")[:700],
                }
                for c in failed_cells
            ],
            "steps": [
                {
                    "kind": s["kind"],
                    "title": s["title"],
                    "status": s["status"],
                    "summary": s["summary"],
                }
                for s in ctx["steps"]
            ],
            "tools": sorted(
                {
                    c["method"]
                    for c in ctx["tool_calls"]
                    if c["method"] != "prov_resolve_path"
                }
            ),
            "files": sorted(ctx["files"]),
        }
        results.append(record)
        (out_dir / f"{task['id']}.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=1), "utf-8"
        )
        for line in record["bounces"]:
            say(f"     bounce  {line}")
        say(
            f"   {record['passed']}/{record['total']} checks, {record['seconds']}s, {record['tokens_in']:,} in ({record['cached']:,} cached) / {record['tokens_out']:,} out, {record['calls']} calls, cells {record['cells']} ({record['cells_failed']} failed), review {record['review']}, ended: {ended}"
        )
        for name, ok, detail in checks:
            say(f"     {'ok  ' if ok else 'FAIL'} {name} — {detail}")
    # Late calls (memory extraction, titles) land after a turn ends: read the usage once more.
    time.sleep(tail)
    for record in results:
        if "frame" in record:
            record["usage_final"] = usage(d, record["frame"])
    summary = {
        "tasks": len([r for r in results if "frame" in r]),
        "all_passed": sum(
            1 for r in results if r.get("total") and r["passed"] == r["total"]
        ),
        "checks_passed": sum(r.get("passed", 0) for r in results),
        "checks_total": sum(r.get("total", 0) for r in results),
        "tokens_in": total_input(d) - start_tokens,
        "seconds": sum(r.get("seconds", 0) for r in results),
        "cells_failed": sum(r.get("cells_failed", 0) for r in results),
    }
    document = {"summary": summary, "results": results}
    (out_dir / "results.json").write_text(
        json.dumps(document, ensure_ascii=False, indent=1), "utf-8"
    )
    say("== summary", json.dumps(summary))
    say("DONE")
    return document


def evaluate(
    out_dir: pathlib.Path,
    *,
    mock: bool = False,
    port: int | None = None,
    data_dir: pathlib.Path | None = None,
    **options: Any,
) -> dict:
    """Run against `port`/`data_dir`, or start an isolated daemon for the run."""
    out_dir = pathlib.Path(out_dir)
    if port is not None:
        if data_dir is None:
            raise ValueError("--port needs the --data-dir of that daemon")
        return run(Daemon(port, data_dir), out_dir, **options)
    out_dir.mkdir(parents=True, exist_ok=True)
    environ: Mapping[str, str] = os.environ
    provider = None
    if mock:
        from harness.live_eval import mock_dump

        mock_port = launcher.free_port()
        provider = mock_dump.start(mock_port, str(out_dir / "mock.jsonl"))
        environ = launcher.mock_environment(os.environ, mock_port)
    try:
        with launcher.isolated_daemon(out_dir, environ=environ) as (served, data):
            return run(Daemon(served, data), out_dir, **options)
    finally:
        if provider is not None:
            provider.shutdown()


def _suffix_map(text: str) -> dict[str, str]:
    return dict(pair.split("=", 1) for pair in filter(None, text.split(",")))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m harness.live_eval.bench", description=__doc__.split("\n\n")[0]
    )
    parser.add_argument("--out", required=True, type=pathlib.Path)
    parser.add_argument("--only", default="", help="comma-separated task ids")
    parser.add_argument("--budget", type=int, default=4_000_000)
    parser.add_argument("--task-cap", type=int, default=900_000)
    parser.add_argument("--tail", type=float, default=90.0)
    parser.add_argument("--suffix-map", default="", help="T01=SCN-FIG,...")
    parser.add_argument("--mock", action="store_true", help="dry run, no model")
    parser.add_argument("--port", type=int, help="a daemon you started")
    parser.add_argument("--data-dir", type=pathlib.Path, help="that daemon's data")
    args = parser.parse_args(argv)
    if args.mock and args.port is not None:
        parser.error("--mock starts its own daemon; leave out --port")
    if (args.port is None) != (args.data_dir is None):
        parser.error("--port and --data-dir go together")
    evaluate(
        args.out,
        mock=args.mock,
        port=args.port,
        data_dir=args.data_dir,
        only=set(filter(None, args.only.split(","))),
        budget=args.budget,
        task_cap=args.task_cap,
        tail=args.tail,
        suffix_map=_suffix_map(args.suffix_map),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
