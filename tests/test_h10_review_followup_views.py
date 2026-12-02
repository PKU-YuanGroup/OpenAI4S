"""H-10: every read-only view shows a review follow-up as its label and findings.

The workbench already drew the follow-up row (the platform handing review
findings back to the agent) as "Review findings · N to check" and the list of
findings. Every other view of a conversation still printed the prompt whole,
as if the user had typed it, protocol words included (`finalize_response`,
`review_outcomes`, `fixed` / `not_reproduced` / `unresolved`): the share view
(the hosted share page and the replay page render it), the self-contained
HTML export and the share bundle a recipient imports. One helper in
`review_followup.py` (`reader_label` / `label_text` / `reader_text`) now says
what a reader is shown for the row, so the views cannot drift. The stored row,
the raw record a package carries, and what the model was sent keep the prompt.

The satellite pages that render the view under a browser are checked in
tests/test_h10_review_followup_pages.py; the Markdown export in
frontend/src/features/sessions/markdown-export.h10.test.ts.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path

from openai4s.server import review_followup as followup_mod
from openai4s.server.session_domain import SessionDomainService
from openai4s.server.share_page import render_page
from openai4s.server.share_projection import ShareProjectionBuilder
from openai4s.store import Store

_PROTOCOL = (
    "finalize_response",
    "review_outcomes",
    "not_reproduced",
    "unresolved",
    "`fixed`",
)
_REPO = Path(__file__).resolve().parents[1]

_META = {
    "review_step_id": "review-1",
    "findings": [
        {
            "id": 1,
            "severity": "high",
            "title": "Reported IC50 does not match the table",
            "detail": "The report says 3.2 uM; ic50.csv row 4 has 32 uM.",
            "evidence": "ic50.csv:4",
        },
        {"id": 3, "severity": "medium", "title": "n is not stated", "detail": ""},
    ],
    "language": "en",
}
_ZH_META = {**_META, "language": "zh"}


def _clean(text: str) -> None:
    for word in _PROTOCOL:
        assert word not in text, word


def _session(tmp_path: Path, *, meta=_META, labelled: bool = True):
    store = Store(tmp_path / "openai4s.db")

    def workspace(root_frame_id, branch_id):
        path = tmp_path / "ws" / root_frame_id / branch_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    domain = SessionDomainService(store, data_dir=tmp_path, workspace=workspace)
    project = store.create_project(name="Study")
    root = store.new_frame(project_id=project["project_id"], kind="turn", status="done")
    workspace(root, root)
    prompt = followup_mod.followup_text(meta)
    rows = [
        ("user", "Fit the dose-response curve", None, 1_000),
        ("assistant", "IC50 is 3.2 uM.", None, 2_000),
        (
            "user",
            prompt,
            (
                {
                    "origin": "review_followup",
                    "review_followup": followup_mod.message_label(meta),
                }
                if labelled
                else None
            ),
            3_000,
        ),
        ("assistant", "Finding 1 was real; IC50 is 32 uM.", None, 4_000),
    ]
    for role, content, metadata, at in rows:
        store.add_message(
            root_frame_id=root,
            branch_id=root,
            frame_id=root,
            role=role,
            content=content,
            metadata=metadata,
            created_at=at,
        )
    builder = ShareProjectionBuilder(
        store, data_dir=tmp_path, workspace=workspace, cas=domain.cas
    )
    return store, domain, builder, root, prompt


def _view(builder, root) -> dict:
    return json.loads(builder.serialize_view(builder.build(root, root)))


def _followup_row(view: dict) -> dict:
    rows = [m for m in view["messages"] if m.get("review_followup")]
    assert len(rows) == 1, view["messages"]
    return rows[0]


# --------------------------------------------------------------------- helper
def test_reader_text_is_the_label_and_findings_never_the_prompt():
    row = {
        "role": "user",
        "content": followup_mod.followup_text(_META),
        "metadata": json.dumps({"review_followup": followup_mod.message_label(_META)}),
    }
    text = followup_mod.reader_text(row)
    assert text.splitlines()[0] == "Review findings · 2 to check"
    assert (
        "- Finding 1 (high): Reported IC50 does not match the table — "
        "The report says 3.2 uM; ic50.csv row 4 has 32 uM." in text
    )
    assert "- Finding 3 (medium): n is not stated" in text
    _clean(text)
    # In the prompt's own language unless a view asks for its own.
    zh_row = {**row, "content": followup_mod.followup_text(_ZH_META)}
    assert followup_mod.reader_text(zh_row).startswith("审核发现 · 待核实 2 条")
    assert "发现 1（high）：Reported IC50" in followup_mod.reader_text(zh_row)
    assert followup_mod.reader_text(zh_row, "en").startswith("Review findings")
    # Any other row is its content, untouched.
    person = {"role": "user", "content": "Review findings on my plot, please"}
    assert followup_mod.reader_text(person) == person["content"]
    assert followup_mod.reader_label(person) is None
    answer = {"role": "assistant", "content": "x", "metadata": row["metadata"]}
    assert followup_mod.reader_label(answer) is None


def test_a_prompt_stored_without_its_label_reads_back_as_the_label_line_alone():
    # A share snapshot exported before H-10 dropped every row's metadata, so
    # its imported follow-up row is the prompt alone.
    for meta, head in ((_META, "Review findings · 2 to check"), (_ZH_META, "审核发现")):
        bare = {"role": "user", "content": followup_mod.followup_text(meta)}
        assert followup_mod.stored_label(bare) == {
            "review_step_id": "",
            "findings": 2,
            "items": [],
        }
        text = followup_mod.reader_text(bare)
        assert text.startswith(head) and "\n" not in text
    # Only our own prompt: a person quoting its first sentence is not one.
    quoted = {"role": "user", "content": "Review findings on your last answer. Why?"}
    assert followup_mod.stored_label(quoted) is None


def test_the_openings_and_label_line_match_the_prompt_and_the_workbench():
    for language, opening in followup_mod._OPENINGS.items():
        assert followup_mod._COPY[language]["lead"].startswith(opening)
    copy = (_REPO / "frontend/src/features/send/review-copy.ts").read_text("utf-8")
    labels = re.findall(r'"review\.followup\.label":\s*"([^"]+)"', copy)
    assert labels == [
        followup_mod._READER_COPY["en"]["label"],
        followup_mod._READER_COPY["zh"]["label"],
    ]


# ------------------------------------------------- share view / replay page
def test_the_share_and_replay_view_shows_the_label_not_the_prompt(tmp_path):
    _store, _domain, builder, root, prompt = _session(tmp_path)
    view = _view(builder, root)
    row = _followup_row(view)
    assert row["role"] == "user"
    assert set(row) == {"seq", "role", "content", "created_at", "review_followup"}
    assert row["review_followup"]["findings"] == 2
    assert [i["title"] for i in row["review_followup"]["items"]] == [
        "Reported IC50 does not match the table",
        "n is not stated",
    ]
    assert row["content"].startswith("Review findings · 2 to check")
    assert "Reported IC50 does not match the table" in row["content"]
    _clean(json.dumps(view, ensure_ascii=False))
    assert prompt not in json.dumps(view, ensure_ascii=False)
    # Every other row keeps exactly the keys and text it had.
    others = [m for m in view["messages"] if not m.get("review_followup")]
    assert [m["content"] for m in others] == [
        "Fit the dose-response curve",
        "IC50 is 3.2 uM.",
        "Finding 1 was real; IC50 is 32 uM.",
    ]
    assert all(set(m) == {"seq", "role", "content", "created_at"} for m in others)


def test_an_unlabelled_followup_shows_the_label_line_alone_in_the_view(tmp_path):
    _store, _domain, builder, root, _prompt = _session(tmp_path, labelled=False)
    row = _followup_row(_view(builder, root))
    assert row["content"] == "Review findings · 2 to check"
    assert row["review_followup"] == {"findings": 2, "items": []}


# --------------------------------------------------------- the HTML export
def test_the_html_export_names_the_automatic_review_and_lists_the_findings(
    tmp_path,
):
    _store, _domain, builder, root, _prompt = _session(tmp_path)
    view = _view(builder, root)
    for language, speaker, head in (
        ("en", "Automatic review", "Review findings · 2 to check"),
        ("zh", "自动审核", "审核发现 · 待核实 2 条"),
    ):
        page = render_page(view, {}, language=language).decode("utf-8")
        _clean(page)
        block = re.search(r'<div class="msg review">(.*?)<div class="msg ', page)
        assert block is not None, page
        assert f'<div class="who">{speaker}</div>' in block.group(1)
        assert head in block.group(1)
        assert "Reported IC50 does not match the table" in block.group(1)
        # The person's own words are still theirs.
        assert '<div class="msg user">' in page


# ----------------------------------------------- the bundle and its import
def test_the_share_bundle_keeps_the_prompt_and_carries_the_label(tmp_path):
    store, domain, builder, root, prompt = _session(tmp_path)
    bundle = builder.serialize_package(builder.build(root, root))
    with zipfile.ZipFile(io.BytesIO(bundle["data"])) as archive:
        session = json.loads(archive.read("session.json"))
    rows = [m for m in session["messages"] if m["metadata"]]
    assert len(rows) == 1
    # What the model was sent stays what an import continues from.
    assert rows[0]["content"] == prompt
    assert rows[0]["metadata"]["origin"] == "review_followup"
    assert rows[0]["metadata"]["review_followup"]["findings"] == 2
    # Every other row is exactly as before: metadata null.
    assert sum(1 for m in session["messages"] if m["metadata"] is None) == 3

    imported = domain.session_import(bundle["data"])
    stored = store.list_branch_message_boundaries(
        imported["root_frame_id"], branch_id=imported["active_branch_id"], limit=None
    )
    labelled = [m for m in stored if followup_mod.reader_label(m)]
    assert len(labelled) == 1
    assert labelled[0]["content"] == prompt
    label = followup_mod.stored_label(labelled[0])
    assert [i["id"] for i in label["items"]] == [1, 3]


# ------------------------------------------------------ the session package
def test_the_session_package_record_stays_the_raw_prompt(tmp_path):
    """Guard: the package's session.json is the raw, complete record.

    The package writes no readable transcript (REPRODUCE.md and DIAGNOSTICS.md
    carry no message text), so H-10 changes nothing in it.
    """

    store, domain, _builder, root, prompt = _session(tmp_path)
    package = domain.session_export(root)
    with zipfile.ZipFile(io.BytesIO(package["data"])) as archive:
        session = json.loads(archive.read("session.json"))
        texts = {
            name: archive.read(name).decode("utf-8", "replace")
            for name in archive.namelist()
            if name.endswith(".md")
        }
    rows = [m for m in session["messages"] if m["content"] == prompt]
    assert len(rows) == 1
    assert rows[0]["metadata"]["review_followup"] == followup_mod.message_label(_META)
    for name, text in texts.items():
        assert "Reported IC50" not in text, name
