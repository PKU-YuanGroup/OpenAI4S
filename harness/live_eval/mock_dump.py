#!/usr/bin/env python3
"""Scripted OpenAI-compatible chat provider for end-to-end checks. Stdlib only.

Usage: python -m harness.live_eval.mock_dump <port> <log.jsonl>

``bench --mock`` starts it in-process instead, for a dry run of the evaluation
that needs no key and no model.

The agent's reply is chosen by a marker in the user's message (``SCN-<NAME>``)
and by how many assistant messages follow it, so the server keeps no state.
A sub-agent is recognised by ``KIDTASK`` in its first user message. Reviewer,
re-check, memory-extractor and other auxiliary calls are recognised by their
prompt. The log holds one small record per request (never whole prompts).
``MOCK_DUMP_DIR=<dir>`` also writes each request body there, prompts included,
to read what the daemon sent.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG_PATH = "mock.jsonl"
LOCK = threading.Lock()
AUX_DELAY = float(os.environ.get("MOCK_AUX_DELAY", "0") or 0)

FOLLOWUP_LEADS = ("Review findings on your last answer", "关于你上一个回答的审核发现")


def text_of(msg: dict) -> str:
    content = msg.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


def cell(code: str, lang: str = "python", say: str = "Running the next step.") -> dict:
    return {"content": f"{say}\n\n```{lang}\n{code}\n```"}


def tool(name: str, args: dict, say: str = "") -> dict:
    return {"content": say, "tool_calls": [{"name": name, "arguments": args}]}


def final(summary: str, bullets: list[str], **extra) -> dict:
    args = {"summary": summary, "completion_bullets": bullets}
    args.update(extra)
    return tool("finalize_response", args)


def last_match(msgs: list[dict], pattern: str) -> str:
    for msg in reversed(msgs):
        found = re.findall(pattern, text_of(msg))
        if found:
            return found[-1]
    return ""


PIPELINE = (
    "import csv\n"
    "with open('result.csv', 'w', newline='') as f:\n"
    "    w = csv.writer(f)\n"
    "    w.writerow(['a', 'b'])\n"
    "    w.writerow([1, 2])\n"
    "print('wrote result.csv')\n"
)

# Kernel state only: a second execution would print "run number 2".
COUNTER = "n = globals().get('_runs', 0) + 1\n_runs = n\nprint('run number', n)"

PLAN = {
    "title": "Compare two groups",
    "rationale": "A small scripted plan for the plan-card check.",
    "confidence": "high",
    "scope_and_risks": "Covers the comparison only; the sample is small.",
    "risks": ["The sample is small"],
    "decisions": ["Which test to report"],
    "steps": [
        {
            "id": "s1",
            "title": "Load the table",
            "detail": "Read the data and check it.",
            "deliverables": ["summary.csv"],
        },
        {
            "id": "s2",
            "title": "Run the test",
            "detail": "Compare the two groups.",
            "deliverables": ["result.csv"],
        },
    ],
}

DELEGATE = (
    "open('sim.py', 'w').write('print(6 * 7)\\n')\n"
    "r = host.delegate('KIDTASK run sim.py as it is, write kid_out.csv with one data row, "
    "then submit.', name='kid', max_turns=4, inputs=['sim.py'])\n"
    "print('RESULT', repr(r)[:900])\n"
    "try:\n"
    "    print('USAGE', r.get('usage'), 'DURATION', r.get('duration_s'))\n"
    "    print('INPUTS', r.get('inputs'), 'CHECK', r.get('inputs_check'), 'DEV', r.get('deviations'))\n"
    "except Exception as exc:\n"
    "    print('envelope read failed', type(exc).__name__, exc)\n"
)

KID = (
    "import csv\n"
    "exec(open('sim.py').read())\n"
    "with open('kid_out.csv', 'w', newline='') as f:\n"
    "    w = csv.writer(f)\n"
    "    w.writerow(['k', 'v'])\n"
    "    w.writerow(['answer', 42])\n"
    "host.submit_output({'summary': 'kid wrote kid_out.csv', 'rows': 1}, ['Wrote kid_out.csv'])\n"
)

NETFETCH = (
    "import urllib.request\n"
    "try:\n"
    "    r = urllib.request.urlopen('https://www.iana.org/', timeout=200)\n"
    "    print('STATUS', r.status, 'BYTES', len(r.read()))\n"
    "except Exception as exc:\n"
    "    print('FETCH FAILED', type(exc).__name__, str(exc)[:240])\n"
)

FIGURES = (
    "import csv\n"
    "import matplotlib\n"
    "matplotlib.use('Agg')\n"
    "import matplotlib.pyplot as plt\n"
    "doses = [0, 1, 2, 4, 8]\n"
    "resp = [1.0, 1.4, 2.1, 3.9, 7.6]\n"
    "with open('doses.csv', 'w', newline='') as f:\n"
    "    w = csv.writer(f)\n"
    "    w.writerow(['dose', 'response'])\n"
    "    w.writerows(zip(doses, resp))\n"
    "fig1, ax1 = plt.subplots()\n"
    "ax1.plot(doses, resp, marker='o')\n"
    "ax1.set_title('Dose response')\n"
    "ax1.set_xlabel('dose')\n"
    "fig2, ax2 = plt.subplots()\n"
    "ax2.bar(doses, resp)\n"
    "ax2.set_title('Trend by dose')\n"
    "fig2.savefig('trend.png', dpi=120)\n"
    "plt.close(fig2)\n"
    "print('made two figures, saved one')\n"
)

LIBRARY = (
    "import csv, sys, warnings\n"
    "import matplotlib\n"
    "matplotlib.use('Agg')\n"
    "import matplotlib.pyplot as plt\n"
    "doses = [0, 1, 2, 4, 8]\n"
    "resp = [1.0, 1.4, 2.1, 3.9, 7.6]\n"
    "with open('samples.csv', 'w', newline='') as f:\n"
    "    w = csv.writer(f)\n"
    "    w.writerow(['sample', 'dose', 'response', 'passed', 'collected'])\n"
    "    for i, (d, r) in enumerate(zip(doses, resp)):\n"
    "        w.writerow(['S%02d' % i, d, r, 'true' if r > 1.5 else 'false', '2026-11-%02d' % (i + 1)])\n"
    "fig, ax = plt.subplots(figsize=(6, 4))\n"
    "ax.plot(doses, resp, marker='o', color='#0b6e99')\n"
    "ax.set_title('Fit of response against dose')\n"
    "ax.set_xlabel('dose (mg)')\n"
    "ax.set_ylabel('response')\n"
    "fig.savefig('fit.pdf')\n"
    "plt.close(fig)\n"
    "with open('notes.md', 'w') as f:\n"
    "    f.write('# Dose notes\\n\\nThe response rises with dose across **five** samples.\\n\\n- slope is positive\\n- no outliers\\n')\n"
    "with open('report.html', 'w') as f:\n"
    "    f.write('<!doctype html><html><head><title>Dose report</title><style>p{color:#333}</style></head>'\n"
    "            '<body><h1>Dose report</h1><p>Five samples, one fit, no outliers.</p></body></html>')\n"
    "with open('calls.vcf', 'w') as f:\n"
    "    f.write('##fileformat=VCFv4.2\\n##contig=<ID=chr1,length=248956422>\\n##contig=<ID=chr2,length=242193529>\\n'\n"
    "            '#CHROM\\tPOS\\tID\\tREF\\tALT\\tQUAL\\tFILTER\\tINFO\\n'\n"
    "            'chr1\\t12345\\trs1\\tA\\tG\\t50\\tPASS\\tDP=20\\n'\n"
    "            'chr1\\t20000\\t.\\tACT\\tA\\t40\\tPASS\\tDP=14\\n'\n"
    "            'chr2\\t5000\\trs2\\tC\\tT\\t60\\tPASS\\tDP=31\\n')\n"
    "with open('peaks.bed', 'w') as f:\n"
    "    f.write('chr1\\t999\\t9000\\tpeak1\\nchr1\\t15000\\t18000\\tpeak2\\n')\n"
    "print('warning: one sample was re-measured', file=sys.stderr)\n"
    "print('wrote 6 files')\n"
    "print('slope = 0.83 per mg')\n"
)

DRAFT_HEAD = (
    "import matplotlib\n"
    "matplotlib.use('Agg')\n"
    "import matplotlib.pyplot as plt\n"
    "doses = [0.5, 1, 2, 4, 8]\n"
    "resp = [1.0, 1.4, 2.1, 3.9, 7.6]\n"
    "fig, ax = plt.subplots(figsize=(5, 3.5))\n"
    "ax.plot(doses, resp, marker='o', color='#0b6e99')\n"
    "ax.set_xlabel('dose (mg)')\n"
    "ax.set_ylabel('response')\n"
)
DRAFT1 = DRAFT_HEAD + (
    "fig.savefig('dose_response.png', dpi=120)\n"
    "plt.close(fig)\n"
    "print('draft 1 saved')\n"
)
DRAFT2 = DRAFT_HEAD + (
    "ax.set_xscale('log')\n"
    "ax.set_title('Response rises with dose')\n"
    "fig.tight_layout()\n"
    "fig.savefig('dose_response.png', dpi=120)\n"
    "plt.close(fig)\n"
    "print('draft 2 saved')\n"
)
DRAFT_FACTS = [
    "dose_response.png is drawn from five dose levels between 0.5 and 8 mg",
    "The dose axis reads best on a log scale",
]
DRAFT_FINAL = dict(
    summary="Drew the dose-response figure twice; the second draft, with a log dose axis, is the one to use.",
    bullets=["Drew a first draft", "Redrew it with a log dose axis and a title"],
)

SCENARIOS: dict[str, object] = {
    # H-38 / H-46: one figure redrawn in a second cell; the completion lists
    # two project facts. The completion is given twice: the pipeline wrap-up
    # may refuse the first.
    "DRAFTS": [
        cell(DRAFT1, say="Drawing the first draft."),
        cell(DRAFT2, say="Redrawing it with a log dose axis and a title."),
        final(
            DRAFT_FINAL["summary"], DRAFT_FINAL["bullets"], project_facts=DRAFT_FACTS
        ),
        final(
            DRAFT_FINAL["summary"], DRAFT_FINAL["bullets"], project_facts=DRAFT_FACTS
        ),
        final(
            DRAFT_FINAL["summary"], DRAFT_FINAL["bullets"], project_facts=DRAFT_FACTS
        ),
    ],
    # H-1 / H-3 / H-4: a cell kills the kernel; the turn must go on.
    "KDEATH": [
        cell("x = 41\nprint('alive', x)"),
        cell("import os, signal\nos.kill(os.getpid(), signal.SIGKILL)"),
        cell(
            "print('after restart')\n"
            "try:\n    print('x is', x)\nexcept NameError:\n    print('x is gone')"
        ),
        final(
            "The second cell killed the kernel on purpose; the third ran in a new one.",
            ["Ran a cell after the kernel was restarted"],
        ),
    ],
    # H-84 / H-86: start a background job, wait for it with the tool.
    "BGWAIT": [
        cell(
            "h = host.exec_background('import time\\ntime.sleep(4)\\nprint(\"bg-done\")')\n"
            "print('EXEC_ID=' + str(h['exec_id']))"
        ),
        lambda msgs: tool(
            "exec_wait",
            {"exec_id": last_match(msgs, r"EXEC_ID=([\w:.-]+)"), "timeout_s": 60},
        ),
        final(
            "The background job finished and printed bg-done.",
            ["Started a background job and waited for it to end"],
        ),
    ],
    # H-22: files delivered without a pipeline script get one reminder.
    "PIPE": [
        cell(PIPELINE),
        final("Wrote result.csv with one data row.", ["Wrote result.csv from a cell"]),
        tool("write_file", {"path": "run_pipeline.py", "content": PIPELINE}),
        cell("exec(open('run_pipeline.py').read())"),
        final(
            "Wrote result.csv with one data row; run_pipeline.py reproduces it.",
            ["Wrote result.csv from a cell", "Saved and ran run_pipeline.py"],
            pipeline_script="run_pipeline.py",
            project_facts=["result.csv has columns a and b"],
        ),
    ],
    # H-5 / H-6 / H-7: the reviewer reads cells through its tools.
    "REVIEW": [
        cell("print(2 + 2)"),
        final("2 + 2 = 4.", ["Computed 2 + 2 in a cell"]),
    ],
    # H-9 / H-10 / H-15: a failed review hands a finding back; the follow-up
    # sends the recorded cell again and must get its recorded result.
    "RVFAIL": {
        "turn": [
            cell(COUNTER),
            final("The counter cell printed run number 7.", ["Ran the counter cell"]),
        ],
        "followup": [
            cell(COUNTER, say="Checking the recorded output again."),
            final(
                "Corrected: the counter cell printed run number 1, not 7.",
                ["Corrected the reported run number"],
                review_outcomes=[
                    {
                        "finding": 1,
                        "outcome": "fixed",
                        "note": "The answer now says run number 1.",
                    }
                ],
            ),
        ],
    },
    # H-40: a stated preference becomes a pending memory.
    "MEMCAP": [
        cell("print('palette noted')"),
        final(
            "From now on every figure uses a colour-blind-safe palette.",
            ["Recorded the palette choice in a cell"],
        ),
    ],
    # H-45: the agent corrects, then forgets, a memory it found.
    "MEMEDIT": [
        tool("memory_search", {"query": "palette"}),
        lambda msgs: tool(
            "memory_update",
            {
                "memory_id": last_match(msgs, r'"memory_id":\s*"([^"]+)"'),
                "content": "The user wants the Okabe-Ito colour-blind-safe palette in every figure.",
                "reason": "The user named the palette.",
            },
        ),
        lambda msgs: tool(
            "memory_forget",
            {
                "memory_id": last_match(msgs, r'"memory_id":\s*"([^"]+)"'),
                "reason": "Scripted check of forget and undo.",
            },
        ),
        final(
            "Updated the palette memory, then forgot it.", ["Changed one memory twice"]
        ),
    ],
    # H-80 .. H-83: the agent asks and waits for the answer.
    "ASK": [
        tool(
            "ask_user",
            {
                "questions": [
                    {
                        "id": "q1",
                        "header": "Test choice",
                        "question": "Which test should I report?",
                        "options": [
                            {
                                "label": "Welch t-test",
                                "description": "Does not assume equal variances.",
                                "pros": "Robust to unequal variances",
                                "cons": "Assumes roughly normal data",
                                "recommended": True,
                            },
                            {
                                "label": "Mann-Whitney U",
                                "description": "Rank based.",
                            },
                        ],
                    }
                ]
            },
        ),
        lambda msgs: final(
            "Answer received: " + text_of(msgs[-1])[:160].replace("\n", " "),
            ["Asked one question and used the answer"],
        ),
    ],
    # H-73: a typed "plan first" reaches the plan card through the tool.
    "PLANMODE": [
        tool("enter_plan_mode", {}),
        {
            "content": "I will load the table, then run the test.\n\n```json\n"
            + json.dumps(PLAN, indent=1)
            + "\n```"
        },
    ],
    # H-67: a request that spells out a skill's name loads it.
    "SKILL": [
        tool("load_skill", {"name": "literature-review"}),
        final("Loaded the literature review skill.", ["Loaded one skill"]),
    ],
    # H-68: the built-in DOI check, one real DOI and one made up.
    "DOI": [
        tool(
            "verify_dois",
            {
                "dois": [
                    "10.1038/nature14539",
                    "10.1371/journal.pmed.0020124",
                    "10.9999/this-doi-was-made-up-1202",
                ]
            },
        ),
        lambda msgs: final(
            "DOI check returned: " + text_of(msgs[-1])[:300].replace("\n", " "),
            ["Checked three DOIs"],
        ),
    ],
    # H-72: batch reading of open-access full text.
    "FETCHMANY": [
        tool(
            "web_fetch_many",
            {
                "dois": ["10.1371/journal.pmed.0020124"],
                "find": ["bias"],
                "max_chars": 1500,
            },
        ),
        lambda msgs: final(
            "Batch read returned: " + text_of(msgs[-1])[:300].replace("\n", " "),
            ["Read one open-access paper"],
        ),
    ],
    # H-74 .. H-78: one sub-agent with an attached input file.
    "DELEG": [
        cell(DELEGATE),
        final(
            "The sub-agent ran sim.py and wrote kid_out.csv.", ["Delegated one task"]
        ),
    ],
    # H-62 / H-63 / H-64: a cell reaches a host that is not on the list.
    "NETASK": [
        cell(NETFETCH),
        lambda msgs: final(
            "The cell's result was: " + text_of(msgs[-1])[-700:].replace("\n", " | "),
            ["Fetched one public page from a cell"],
        ),
    ],
    # H-16 / H-21 / H-23 / H-27: one figure left open, one saved, one table.
    "FIG": [
        cell(FIGURES),
        final(
            "Made a dose-response figure and saved trend.png and doses.csv.",
            ["Plotted the dose response", "Saved trend.png and doses.csv"],
        ),
    ],
    # H-90 / H-91 / H-92: a PDF figure, a Markdown note, an HTML report, a typed table.
    "LIB": [
        cell(LIBRARY),
        final(
            "Saved the fit as fit.pdf, with notes.md, report.html and samples.csv.",
            [
                "Fitted response against dose",
                "Saved fit.pdf, notes.md, report.html and samples.csv",
            ],
        ),
    ],
}


def decide(body: dict) -> tuple[str, dict, dict]:
    msgs = body.get("messages") or []
    tools = [(t.get("function") or {}).get("name") for t in body.get("tools") or []]
    system = text_of(msgs[0]) if msgs and msgs[0].get("role") == "system" else ""
    n_asst = sum(1 for m in msgs if m.get("role") == "assistant")
    last = msgs[-1] if msgs else {}
    seen = {"last_role": last.get("role"), "last_head": text_of(last)[:400]}
    everything = "\n".join(text_of(m) for m in msgs)
    if system.startswith("You are the Reviewer re-checking"):
        verdict = {
            "verdict": "pass",
            "summary": "The corrected answer matches the recorded cell output.",
            "issues": [],
        }
        return "reviewer:recheck", {"content": json.dumps(verdict)}, seen
    if system.startswith("You are the Reviewer"):
        if "list_cells" in tools and n_asst == 0:
            return "reviewer:list_cells", tool("list_cells", {}), seen
        if "read_cell" in tools and n_asst == 1:
            return "reviewer:read_cell", tool("read_cell", {"cell_index": 1}), seen
        if "run number 7" in everything:
            verdict = {
                "verdict": "issues",
                "summary": "The answer misreports the cell output.",
                "issues": [
                    {
                        "kind": "wrong",
                        "severity": "high",
                        "title": "Reported run number does not match the cell output",
                        "detail": "The answer says run number 7; cell 1 printed run number 1.",
                        "evidence": "cell 1 stdout: run number 1",
                    }
                ],
            }
            return "reviewer:issues", {"content": json.dumps(verdict)}, seen
        verdict = {
            "verdict": "pass",
            "summary": "The answer matches the recorded cell output.",
            "issues": [],
        }
        return "reviewer:verdict", {"content": json.dumps(verdict)}, seen
    first_user = next((text_of(m) for m in msgs if m.get("role") == "user"), "")
    if "KIDTASK" in first_user:
        if n_asst == 0:
            return "kid:0", cell(KID, say="Doing the delegated task."), seen
        again = "host.submit_output({'summary': 'kid done'}, ['Wrote kid_out.csv'])"
        return f"kid:{n_asst}", cell(again, say="Submitting."), seen
    if "finalize_response" not in tools and "enter_plan_mode" not in tools:
        # A plan turn's draft call has no completion tool; it follows the
        # assistant's `enter_plan_mode` call (a title call has no assistant).
        marked_plan = "SCN-PLANMODE" in everything and n_asst >= 1
        if not marked_plan:
            if '"lifetime"' in everything:
                items = []
                if "colour-blind" in everything or "色盲" in everything:
                    items = [
                        {
                            "text": "The user wants a colour-blind-safe palette in every figure.",
                            "lifetime": "durable",
                            "category": "preference",
                            "scope": "person",
                            "action": "add",
                            "into": None,
                        }
                    ]
                alias = re.search(
                    r"^(m\d+): " + re.escape(DRAFT_FACTS[0]) + "$", everything, re.M
                )
                if alias:
                    items = [
                        {
                            "text": "Every figure in this project uses exactly five dose levels.",
                            "lifetime": "durable",
                            "category": "fact",
                            "scope": "project",
                            "action": "merge",
                            "into": alias.group(1),
                        }
                    ]
                return "memory", {"content": json.dumps(items)}, seen
            return "aux", {"content": "Scripted check"}, seen
    marked = [
        i
        for i, m in enumerate(msgs)
        if m.get("role") == "user" and "SCN-" in text_of(m)
    ]
    if not marked:
        return (
            "agent:nomark",
            final("No scenario marker.", ["Answered the question"]),
            seen,
        )
    idx = marked[-1]
    name = re.search(r"SCN-([A-Z]+)", text_of(msgs[idx])).group(1)
    script = SCENARIOS.get(name, [])
    start, phase = idx, ""
    if isinstance(script, dict):
        follow = [
            i
            for i, m in enumerate(msgs)
            if i > idx
            and m.get("role") != "assistant"
            and any(lead in text_of(m) for lead in FOLLOWUP_LEADS)
        ]
        if follow:
            start, phase, script = follow[-1], ":followup", script.get("followup", [])
        else:
            script = script.get("turn", [])
    step = sum(1 for m in msgs[start + 1 :] if m.get("role") == "assistant")
    if step < len(script):
        item = script[step]
        return (
            f"agent:{name}{phase}:{step}",
            (item(msgs) if callable(item) else item),
            seen,
        )
    return (
        f"agent:{name}{phase}:{step}",
        final("Nothing further to do.", ["Answered the question"]),
        seen,
    )


def tool_calls_json(reply: dict) -> list[dict]:
    return [
        {
            "index": n,
            "id": "call_" + uuid.uuid4().hex[:12],
            "type": "function",
            "function": {"name": tc["name"], "arguments": json.dumps(tc["arguments"])},
        }
        for n, tc in enumerate(reply.get("tool_calls") or [])
    ]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:  # quiet
        return

    def do_GET(self) -> None:
        body = json.dumps({"object": "list", "data": [{"id": "mock-model"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {}
        kind, reply, seen = decide(body)
        dump = os.environ.get("MOCK_DUMP_DIR")
        if dump:
            with LOCK:
                count = len(os.listdir(dump))
                # `kind` is built from the request, so the file is written only
                # where it stays inside the dump directory.
                root = os.path.realpath(dump)
                name = os.path.realpath(
                    os.path.join(root, f"req-{count:03d}-{kind}.json")
                )
                if count < 400 and name.startswith(root + os.sep):
                    with open(name, "w", encoding="utf-8") as fh:
                        fh.write(json.dumps(body, ensure_ascii=False))
        # MOCK_AUX_DELAY=<seconds>: a slow title / summary model, so what the
        # page shows while it waits can be observed.
        if kind == "aux" and AUX_DELAY:
            time.sleep(AUX_DELAY)
        stream = bool(body.get("stream"))
        with LOCK, open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "t": round(time.time(), 2),
                        "kind": kind,
                        "stream": stream,
                        "n_msgs": len(body.get("messages") or []),
                        "n_tools": len(body.get("tools") or []),
                        **seen,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
        model = body.get("model") or "mock-model"
        calls = tool_calls_json(reply)
        finish = "tool_calls" if calls else "stop"
        usage = {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}
        if not stream:
            message = {"role": "assistant", "content": reply.get("content") or ""}
            if calls:
                message["tool_calls"] = [
                    {k: v for k, v in c.items() if k != "index"} for c in calls
                ]
            payload = json.dumps(
                {
                    "id": "chatcmpl-mock",
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": model,
                    "choices": [
                        {"index": 0, "message": message, "finish_reason": finish}
                    ],
                    "usage": usage,
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        base = {
            "id": "chatcmpl-mock",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": model,
        }
        frames = [
            {
                **base,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", "content": ""},
                        "finish_reason": None,
                    }
                ],
            }
        ]
        content = reply.get("content") or ""
        for i in range(0, len(content), 80):
            frames.append(
                {
                    **base,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"content": content[i : i + 80]},
                            "finish_reason": None,
                        }
                    ],
                }
            )
        for call in calls:
            frames.append(
                {
                    **base,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"tool_calls": [call]},
                            "finish_reason": None,
                        }
                    ],
                }
            )
        frames.append(
            {
                **base,
                "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
                "usage": usage,
            }
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        for frame in frames:
            self.wfile.write(b"data: " + json.dumps(frame).encode() + b"\n\n")
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True


def start(port: int, log_path: str) -> ThreadingHTTPServer:
    """Serve on 127.0.0.1:<port> from a daemon thread; `shutdown()` stops it."""
    global LOG_PATH
    LOG_PATH = log_path
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main(argv: list[str]) -> int:
    global LOG_PATH
    port = int(argv[0]) if argv else 8930
    LOG_PATH = argv[1] if len(argv) > 1 else LOG_PATH
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    print(f"mock provider on 127.0.0.1:{port}, log {LOG_PATH}", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
