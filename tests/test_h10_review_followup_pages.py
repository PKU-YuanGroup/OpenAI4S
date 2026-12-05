"""H-10: the share and replay pages show a review follow-up as the review's line.

Both satellite pages render the share view (`serialize_view`). A follow-up
row there now carries a `review_followup` key (count and findings) and a
`content` that is the label text; the pages draw that row as the automatic
review speaking -- "Automatic review" / "自动审核", the label line and the
findings -- not as a "user" bubble. These run the shipped classic scripts
under node against a minimal DOM, fed a view the real serializer built.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from openai4s.server import review_followup as followup_mod
from openai4s.server.session_domain import SessionDomainService
from openai4s.server.share_projection import ShareProjectionBuilder
from openai4s.store import Store

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="no node on this machine")

_WEBUI = Path(__file__).resolve().parents[1] / "openai4s" / "server" / "webui"
_PROTOCOL = ("finalize_response", "review_outcomes", "not_reproduced", "unresolved")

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

# A DOM just large enough for the two pages: elements, text nodes, ids.
_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const [script, lang, viewJson] = process.argv.slice(1);
const view = JSON.parse(viewJson);
class Text { constructor(t) { this.textContent = String(t); } }
class El {
  constructor(tag) {
    this.tagName = tag.toUpperCase(); this.childNodes = []; this.className = "";
    this._text = ""; this.attrs = {}; this.style = {}; this.dataset = {};
  }
  appendChild(c) { c.parentNode = this; this.childNodes.push(c); return c; }
  remove() {
    const k = this.parentNode ? this.parentNode.childNodes : [];
    if (k.indexOf(this) >= 0) k.splice(k.indexOf(this), 1);
  }
  get textContent() {
    return this.childNodes.length ? this.childNodes.map((c) => c.textContent).join("|") : this._text;
  }
  set textContent(v) { this.childNodes = []; this._text = v == null ? "" : String(v); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
}
const ids = {};
const document = {
  documentElement: { lang },
  createElement: (t) => new El(t),
  createTextNode: (t) => new Text(t),
  getElementById: (id) => ids[id] || (ids[id] = new El("div")),
  querySelector: () => null,
  querySelectorAll: () => [],
};
const location = {
  hash: "#f-1", pathname: "/replay", search: "", origin: "http://share.test",
  replace() {},
};
function reply(body) {
  return Promise.resolve({ status: 200, ok: true, json: () => Promise.resolve(body) });
}
function fetch(url) {
  if (/\/replay$/.test(url) || url === "/api/view") return reply(view);
  if (/\/frames\?/.test(url)) return reply({ frames: [] });
  return reply({});
}
const context = {
  document, location, fetch, URLSearchParams, setTimeout, console,
  navigator: { language: lang },
  window: { location },
};
vm.runInNewContext(fs.readFileSync(script, "utf8"), context);
setTimeout(() => {
  const host = ids.transcript || ids.messages;
  console.log(JSON.stringify(host.childNodes.map((n) => ({ cls: n.className, text: n.textContent }))));
}, 50);
"""


def _view(tmp_path: Path) -> dict:
    store = Store(tmp_path / "openai4s.db")

    def workspace(root_frame_id, branch_id):
        path = tmp_path / "ws" / root_frame_id / branch_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    domain = SessionDomainService(store, data_dir=tmp_path, workspace=workspace)
    project = store.create_project(name="Study")
    root = store.new_frame(project_id=project["project_id"], kind="turn", status="done")
    workspace(root, root)
    for role, content, metadata, at in (
        ("user", "Fit the dose-response curve", None, 1_000),
        ("assistant", "IC50 is 3.2 uM.", None, 2_000),
        (
            "user",
            followup_mod.followup_text(_META),
            {
                "origin": "review_followup",
                "review_followup": followup_mod.message_label(_META),
            },
            3_000,
        ),
        ("assistant", "Finding 1 was real; IC50 is 32 uM.", None, 4_000),
    ):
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
    return json.loads(builder.serialize_view(builder.build(root, root)))


def _render(page: str, lang: str, view: dict) -> list[dict]:
    out = subprocess.run(
        [NODE, "-e", _HARNESS, str(_WEBUI / page), lang, json.dumps(view)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert out.returncode == 0, out.stderr[:800]
    return json.loads(out.stdout)


@pytest.mark.parametrize("page", ["replay.js", "share/share.js"])
@pytest.mark.parametrize(
    ("lang", "speaker", "head"),
    [
        ("en", "Automatic review", "Review findings · 2 to check"),
        ("zh", "自动审核", "审核发现 · 待核实 2 条"),
    ],
)
def test_the_page_draws_the_followup_as_the_review_line(
    tmp_path, page, lang, speaker, head
):
    boxes = _render(page, lang, _view(tmp_path))
    texts = [box["text"] for box in boxes]
    assert any("Fit the dose-response curve" in text for text in texts)
    review = [box for box in boxes if "review-followup" in box["cls"]]
    assert len(review) == 1, boxes
    parts = review[0]["text"].split("|")
    assert parts[:2] == [speaker, head]
    assert "Reported IC50 does not match the table" in review[0]["text"]
    assert "The report says 3.2 uM; ic50.csv row 4 has 32 uM." in review[0]["text"]
    assert "n is not stated" in review[0]["text"]
    # Not the person speaking, and no protocol word anywhere on the page.
    assert "user" not in review[0]["cls"].split()
    assert sum(1 for box in boxes if "user" in box["cls"].split()) == 1
    for word in _PROTOCOL:
        assert all(word not in text for text in texts), word
