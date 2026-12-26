"""The share page's preview of a CSV, read off the page a visitor opens.

`share.js` is self-contained, so it reads a CSV itself. It split the text at
every line break and comma: a quoted comma moved the values behind it one
column over, a line break inside a cell made a second row of the rest, and the
quotes stayed on the page. It also drew the first 200 lines and did not say so.

The shipped script runs under node against a minimal DOM, on the snapshot the
real router serves, and each file's card is clicked. That the page reads any
text as the workbench does is a property in `frontend/src/properties`.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess

import pytest

from openai4s.server.gateway import _load_share_assets
from openai4s.server.session_domain import SessionDomainService
from openai4s.server.share_projection import ShareProjectionBuilder
from openai4s.server.share_router import ShareRouter
from openai4s.server.share_service import ShareService
from openai4s.store import Store

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="no node on this machine")

_MARKUP = "<img src=x onerror=alert(1)>"


def _long(count: int) -> str:
    """Rows of two lines each, a blank line behind every one."""
    return "n,note\n" + "".join(f'{n},"a\nb"\n\n' for n in range(1, count + 1))


_FILES = {
    "quoted.csv": 'gene,function,"dose\n(mM)"\r\n'
    'TP53,"kinase, putative",1.8\r\n'
    'BRCA1,"DNA repair",-1.1\r\n'
    'ATM,"first line\nsecond ""line""",0.4\r\n',
    "inches.csv": 'id,name,OD\n1,12" pipe,8.6\n2,elbow,6.6\n3,5" tee,5.5\n4,"cap,4.5\n',
    "markup.csv": f'{_MARKUP},note\n1,"<b>x</b>, {_MARKUP}"\n',
    "rows_200.csv": _long(200),
    "rows_201.csv": _long(201),
}

# A DOM just large enough for the page. Text is only ever text here: a cell
# written as markup would have none.
_PAGE = r"""
const { script, lang, replies } = JSON.parse(require("fs").readFileSync(0, "utf8"));
class El {
  constructor(tag) { this.tag = tag; this.childNodes = []; this.text = ""; }
  appendChild(child) { this.childNodes.push(child); return child; }
  set textContent(value) { this.childNodes = []; this.text = String(value); }
}
const ids = {};
const byId = (id) => (ids[id] = ids[id] || new El("div"));
require("vm").runInNewContext(script, {
  document: {
    createElement: (tag) => new El(tag),
    createTextNode: () => new El("#text"),
    getElementById: byId,
    querySelectorAll: () => [],
  },
  fetch: async (path) => ({
    ok: true, json: async () => JSON.parse(replies[path]), text: async () => replies[path],
  }),
  navigator: { language: lang },
  window: { location: { origin: "http://share.test" } },
});
const settle = () => new Promise(setImmediate);
const all = (node, tag) =>
  (node.tag === tag ? [node] : []).concat(...node.childNodes.map((child) => all(child, tag)));
(async () => {
  await settle();
  const shown = {};
  for (const card of byId("artifact-grid").childNodes) {
    card.onclick();
    await settle();
    const preview = byId("preview-body");
    shown[card.childNodes[0].text] = {
      rows: all(preview, "tr").map((tr) => tr.childNodes.map((cell) => [cell.tag, cell.text])),
      notes: all(preview, "p").map((note) => note.text),
    };
  }
  console.log(JSON.stringify(shown));
})();
"""


@pytest.fixture(scope="module")
def replies(tmp_path_factory) -> dict[str, str]:
    """What the router answers for a shared session that holds `_FILES`."""
    data_dir = tmp_path_factory.mktemp("share")
    store = Store(data_dir / "openai4s.db")

    def workspace(root_frame_id, branch_id):
        path = data_dir / "ws" / root_frame_id / branch_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    domain = SessionDomainService(store, data_dir=data_dir, workspace=workspace)
    project = store.create_project(name="Study")
    root = store.new_frame(project_id=project["project_id"], kind="turn", status="done")
    cell = store.log_cell(
        frame_id=root,
        root_frame_id=root,
        project_id=project["project_id"],
        code="df.to_csv(name)",
        result={"id": "c1", "stdout": "", "stderr": "", "error": None},
        cell_index=1,
        state_revision=1,
        visibility="scientific",
    )
    for name, text in _FILES.items():
        table = workspace(root, root) / name
        table.write_bytes(text.encode("utf-8"))
        store.save_artifact(
            path=str(table),
            filename=name,
            content_type="text/csv",
            size_bytes=table.stat().st_size,
            checksum=hashlib.sha256(table.read_bytes()).hexdigest(),
            producing_cell_id=cell,
            frame_id=root,
            root_frame_id=root,
            project_id=project["project_id"],
        )
    service = ShareService(
        store,
        builder=ShareProjectionBuilder(
            store, data_dir=data_dir, workspace=workspace, cas=domain.cas
        ),
        shares_dir=data_dir / "shares",
        public_url=lambda share_id: f"https://{share_id}.example.org/",
        active_branch=store.active_session_branch,
    )
    router = ShareRouter(service, _load_share_assets())
    share_id = service.create(root)["share_id"]

    def get(path: str) -> str:
        reply = router.handle(
            {
                "share_id": share_id,
                "method": "GET",
                "path": path,
                "query": "",
                "headers": {},
            }
        )
        assert reply["status"] == 200, path
        body = reply["body"]
        data = body if isinstance(body, bytes) else b"".join(body)
        return data.decode("utf-8")

    paths = ["/static/share.js", "/api/meta", "/api/view"]
    for artifact in json.loads(get("/api/view"))["artifacts"]:
        paths.append(f"/api/artifacts/{artifact['sha256']}")
    return {path: get(path) for path in paths}


def _previews(replies: dict[str, str], lang: str) -> dict[str, dict]:
    page = {"script": replies["/static/share.js"], "lang": lang, "replies": replies}
    done = subprocess.run(
        [NODE, "-e", _PAGE],
        input=json.dumps(page),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr[:800]
    shown = json.loads(done.stdout)
    assert set(shown) == set(_FILES)
    return shown


@pytest.fixture(scope="module")
def previews(replies) -> dict[str, dict]:
    return _previews(replies, "en")


def _cells(preview: dict) -> list[list[str]]:
    header, *rows = preview["rows"]
    assert {tag for tag, _ in header} == {"th"}
    assert {tag for row in rows for tag, _ in row} == {"td"}
    return [[text for _, text in row] for row in preview["rows"]]


def test_a_quoted_cell_is_one_cell(previews):
    assert _cells(previews["quoted.csv"]) == [
        ["gene", "function", "dose\n(mM)"],
        ["TP53", "kinase, putative", "1.8"],
        ["BRCA1", "DNA repair", "-1.1"],
        ["ATM", 'first line\nsecond "line"', "0.4"],
    ]


def test_a_quote_that_quotes_no_cell_is_text(previews):
    """The table whose inch marks hid two rows in the workbench's viewer."""
    assert _cells(previews["inches.csv"]) == [
        ["id", "name", "OD"],
        ["1", '12" pipe', "8.6"],
        ["2", "elbow", "6.6"],
        ["3", '5" tee', "5.5"],
        ["4", '"cap', "4.5"],
    ]


def test_markup_in_a_cell_is_shown_as_text(previews):
    assert _cells(previews["markup.csv"]) == [
        [_MARKUP, "note"],
        ["1", f"<b>x</b>, {_MARKUP}"],
    ]


def test_the_page_says_when_it_leaves_rows_out(replies, previews):
    chinese = _previews(replies, "zh-CN")
    first_200 = [["n", "note"]] + [[str(n), "a\nb"] for n in range(1, 201)]

    for shown in (previews, chinese):
        assert _cells(shown["rows_200.csv"]) == first_200
        assert _cells(shown["rows_201.csv"]) == first_200
        assert shown["rows_200.csv"]["notes"] == []
    assert previews["rows_201.csv"]["notes"] == ["Only the first 200 rows are shown."]
    assert chinese["rows_201.csv"]["notes"] == ["只显示前 200 行。"]
