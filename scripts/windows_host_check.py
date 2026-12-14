"""Steps 5 and 7 of the Windows host checklist, and the record they feed.

docs/release-validation.md, "Windows host acceptance before approval". This
runs on the Windows side against the daemon the shipped launcher started
inside WSL2, over the loopback port the launcher forwards. It reuses the
installed-runtime smoke's HTTP client and checks, so a Cell, a captured file
and an exact version mean here what they mean there.

    sample   create a session, run two Python Cells: one writes
             windows-check.csv and draws an unsaved figure, the next rewrites
             the CSV. Writes the ids and the first version's SHA-256 to --state.
    readback after a relaunch: both Cells and both CSV versions are listed, and
             the first version's bytes still hash to what --state recorded.
    record   assemble the schema 1 host record from the step files.

The access token comes from OPENAI4S_TOKEN and never reaches a file or stdout.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from installed_runtime_smoke import (  # noqa: E402
    Api,
    SmokeFailure,
    binding_for,
    check_cell,
    check_png,
    check_version_bytes,
    figure_name,
    sha256_bytes,
)

CSV = "windows-check.csv"
FIRST = b"a,b\n1,42\n"
SECOND = b"a,b\n2,84\n"
STEPS = (
    "zip_digest",
    "cmd_start",
    "browser_auth",
    "python_sample",
    "wsl_restart_readback",
    "relaunch_readback",
    "r_unavailable",
    "sandbox_enforced",
    "status_stop",
)


def _api(port: int) -> Api:
    token = os.environ.get("OPENAI4S_TOKEN", "").strip()
    if not token:
        raise SystemExit("OPENAI4S_TOKEN is not set")
    return Api(port, token)


def _execute(api: Api, frame: str, code: str, check: str) -> None:
    payload = api.json(
        "POST",
        f"/api/v1/frames/{frame}/kernel/execute",
        {"language": "python", "code": code, "wait": True},
        timeout=600,
        check=check,
    )
    check_cell(payload, check=check)


def _entry(api: Api, frame: str, marker: str, check: str) -> dict:
    log = api.json("GET", f"/api/v1/frames/{frame}/execution-log", check=check)
    rows = [
        e
        for e in (log or {}).get("entries") or []
        if isinstance(e, dict) and marker in str(e.get("source") or "")
    ]
    if len(rows) != 1:
        raise SmokeFailure(check, f"{len(rows)} Cell(s) match {marker!r}, expected 1")
    if str(rows[0].get("status") or "") != "ok" or rows[0].get("error"):
        raise SmokeFailure(check, f"the Cell {marker!r} is not recorded as a success")
    return rows[0]


def _version_row(api: Api, artifact: str, version: str, check: str) -> dict:
    quoted = urllib.parse.quote(artifact, safe="")
    listing = api.json("GET", f"/api/v1/artifacts/{quoted}/versions", check=check)
    for row in (listing or {}).get("versions") or []:
        if isinstance(row, dict) and row.get("version_id") == version:
            return row
    raise SmokeFailure(check, f"artifact {artifact} does not list {version}")


def sample(port: int, state_path: Path) -> dict:
    check = "python_sample"
    api = _api(port)
    project = api.json(
        "POST", "/api/v1/projects", {"name": "windows host check"}, check=check
    )
    project_id = str(project.get("project_id") or project.get("id") or "")
    frame = api.json("POST", "/api/v1/frames", {"project_id": project_id}, check=check)
    frame_id = str(frame.get("id") or frame.get("frame_id") or "")
    if not (project_id and frame_id):
        raise SmokeFailure(check, "the daemon did not create a project and session")
    _execute(
        api,
        frame_id,
        "from pathlib import Path\n"
        f"Path({CSV!r}).write_text('a,b\\n1,42\\n', encoding='utf-8')\n"
        "import matplotlib\n"
        "matplotlib.use('Agg')\n"
        "import matplotlib.pyplot as plt\n"
        "plt.figure()\n"
        "plt.plot([0, 1, 2], [0, 1, 0])\n"
        "print('windows check one')\n",
        check,
    )
    entry = _entry(api, frame_id, "windows check one", check)
    csv_row = binding_for(entry, CSV, check=check)
    artifact = str(csv_row["artifact_id"])
    first = str(csv_row["version_id"])
    first_sha = check_version_bytes(
        api.download(str(csv_row["url"]), check=check),
        _version_row(api, artifact, first, check),
        expected=FIRST,
        check=check,
    )
    figure = figure_name(entry)
    fig_row = binding_for(entry, figure, check=check)
    fig_body = api.download(str(fig_row["url"]), check=check)
    check_png(fig_body, check=check)
    _execute(
        api,
        frame_id,
        "from pathlib import Path\n"
        f"Path({CSV!r}).write_text('a,b\\n2,84\\n', encoding='utf-8')\n"
        "print('windows check two')\n",
        check,
    )
    entry = _entry(api, frame_id, "windows check two", check)
    row = binding_for(entry, CSV, check=check)
    if str(row["artifact_id"]) != artifact:
        raise SmokeFailure(check, "the rewrite minted a different Artifact")
    second = str(row["version_id"])
    if second == first:
        raise SmokeFailure(check, "the rewrite did not mint a second version")
    second_sha = check_version_bytes(
        api.download(str(row["url"]), check=check),
        _version_row(api, artifact, second, check),
        expected=SECOND,
        check=check,
    )
    quoted = urllib.parse.quote(first, safe="")
    if (
        sha256_bytes(api.download(f"/api/v1/artifacts/versions/{quoted}", check=check))
        != first_sha
    ):
        raise SmokeFailure(check, "the first version's bytes changed after the rewrite")
    state = {
        "project_id": project_id,
        "frame_id": frame_id,
        "csv_artifact_id": artifact,
        "csv_first_version": first,
        "csv_first_sha256": first_sha,
        "csv_second_version": second,
        "csv_second_sha256": second_sha,
        "figure": figure,
    }
    state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    return state


def readback(port: int, state_path: Path) -> dict:
    check = "relaunch_readback"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    api = _api(port)
    frame = state["frame_id"]
    _entry(api, frame, "windows check one", check)
    _entry(api, frame, "windows check two", check)
    for key in ("csv_first_version", "csv_second_version"):
        _version_row(api, state["csv_artifact_id"], state[key], check)
    quoted = urllib.parse.quote(state["csv_first_version"], safe="")
    body = api.download(f"/api/v1/artifacts/versions/{quoted}", check=check)
    actual = sha256_bytes(body)
    if actual != state["csv_first_sha256"] or body != FIRST:
        raise SmokeFailure(
            check,
            f"the first version reads back as {actual[:12]}, "
            f"not {state['csv_first_sha256'][:12]}",
        )
    return {"first_version_sha256": actual}


def record(args: argparse.Namespace) -> dict:
    steps_dir = Path(args.steps)
    steps = {}
    for name in STEPS:
        path = steps_dir / f"{name}.json"
        if path.is_file():
            steps[name] = json.loads(path.read_text(encoding="utf-8-sig"))
        else:
            steps[name] = {"status": "not_run"}
    host = json.loads(Path(args.host).read_text(encoding="utf-8-sig"))
    document = {
        "format": "openai4s-windows-host-record",
        "schema_version": 1,
        "candidate": json.loads(Path(args.candidate).read_text(encoding="utf-8-sig")),
        "host": host,
        "isolation": {
            "wsl_distro": args.distro,
            "throwaway_distro": True,
            "linux_user": args.user,
            "wsl_data_dir": args.data_dir,
            "port": args.port,
        },
        "steps": steps,
        "r_channel": "not_exercised",
        "recorded_at": args.recorded_at,
        "notes": args.notes,
    }
    Path(args.out).write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return document


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("sample", "readback"):
        p = sub.add_parser(name)
        p.add_argument("--port", type=int, required=True)
        p.add_argument("--state", type=Path, required=True)
    p = sub.add_parser("record")
    p.add_argument("--candidate", required=True)
    p.add_argument("--steps", required=True)
    p.add_argument("--host", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--distro", required=True)
    p.add_argument("--user", required=True)
    p.add_argument("--data-dir", required=True)
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--recorded-at", required=True)
    p.add_argument("--notes", required=True)
    args = parser.parse_args()
    try:
        if args.cmd == "sample":
            result = sample(args.port, args.state)
        elif args.cmd == "readback":
            result = readback(args.port, args.state)
        else:
            record(args)
            return 0
    except SmokeFailure as failure:
        print(f"FAILED: {failure}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
