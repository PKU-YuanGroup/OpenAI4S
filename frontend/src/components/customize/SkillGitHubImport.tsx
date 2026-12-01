import { useState } from "preact/hooks";
import { LANG } from "../../i18n";
import { copyLookup } from "../../i18n/copy";
import { api, apiErrorText } from "../../features/customize/api";
import { refreshCustTab } from "../../features/customize/actions";
import { asList, asString, dropSkillsCatalog } from "../../features/customize/host";

type Row = Record<string, unknown>;

/** G-121: import Skills from a public GitHub repository. */
export const ghT = copyLookup({
  zh: {
    "gh.open": "从 GitHub 导入",
    "gh.title": "从 GitHub 导入技能",
    "gh.hint": "填写 owner/repo，可加 @分支或标签 和 /目录。仓库按你的网络设置下载；其中的辅助代码（kernel.py）只做语法检查，导入时不会运行。",
    "gh.spec": "owner/repo[@ref][/path]",
    "gh.find": "查找技能",
    "gh.finding": "正在读取仓库…",
    "gh.found": "在 {0} 的提交 {1} 中找到 {2} 个技能：",
    "gh.none": "这个仓库里没有找到 SKILL.md。",
    "gh.helper": "含辅助代码",
    "gh.import": "导入所选",
    "gh.done": "已导入 {0} 个技能。",
    "gh.failed": "{0}：{1}",
  },
  en: {
    "gh.open": "Import from GitHub",
    "gh.title": "Import skills from GitHub",
    "gh.hint": "Give owner/repo, optionally @branch-or-tag and /directory. The repository is downloaded under your network settings; helper code (kernel.py) is syntax-checked and never run during import.",
    "gh.spec": "owner/repo[@ref][/path]",
    "gh.find": "Find skills",
    "gh.finding": "Reading the repository…",
    "gh.found": "Found {2} skills in {0} at commit {1}:",
    "gh.none": "No SKILL.md was found in this repository.",
    "gh.helper": "has helper code",
    "gh.import": "Import selected",
    "gh.done": "Imported {0} skills.",
    "gh.failed": "{0}: {1}",
  },
});

/** The lines an install answer turns into: how many went in, and why the rest did not. */
export function githubImportSummary(results: unknown): { ok: number; failed: string[] } {
  const rows = asList(results) as Row[];
  return {
    ok: rows.filter((row) => row.ok === true).length,
    failed: rows
      .filter((row) => row.ok !== true)
      .map((row) => ghT("gh.failed", asString(row.dir) || "?", asString(row.error))),
  };
}

export function SkillGitHubImport() {
  const [spec, setSpec] = useState("");
  const [busy, setBusy] = useState(false);
  const [scan, setScan] = useState<Row | null>(null);
  const [picked, setPicked] = useState<Record<string, boolean>>({});
  const [note, setNote] = useState<{ text: string; err?: boolean; lines?: string[] } | null>(null);
  const skills = scan ? (asList(scan.skills) as Row[]) : [];
  const chosen = skills.map((s) => asString(s.dir)).filter((dir) => picked[dir]);
  return (
    <div class="cust-row gh-import" data-skill-github="">
      <div class="info">
        <div class="nm">{ghT("gh.title")}</div>
        <div class="ds">{ghT("gh.hint")}</div>
        <div class="job-submit">
          <input
            class="cust-input"
            placeholder={ghT("gh.spec")}
            aria-label={ghT("gh.spec")}
            value={spec}
            onInput={(e) => setSpec((e.target as HTMLInputElement).value)}
          />
          <button
            type="button"
            class="outline-btn small"
            disabled={busy || !spec.trim()}
            onClick={async () => {
              setBusy(true);
              setNote({ text: ghT("gh.finding") });
              setScan(null);
              try {
                const found = await api("/skills/import/github/scan", {
                  method: "POST",
                  body: JSON.stringify({ spec: spec.trim() }),
                });
                setScan(found);
                const all: Record<string, boolean> = {};
                (asList(found.skills) as Row[]).forEach((s) => (all[asString(s.dir)] = true));
                setPicked(all);
                setNote(null);
              } catch (e) {
                setNote({ text: apiErrorText(e), err: true });
              }
              setBusy(false);
            }}
          >
            {ghT("gh.find")}
          </button>
        </div>
        {scan ? (
          <div class="ds">
            {skills.length
              ? ghT("gh.found", asString(scan.repo), asString(scan.commit).slice(0, 12) || asString(scan.ref), skills.length)
              : ghT("gh.none")}
          </div>
        ) : null}
        {skills.map((s) => {
          const dir = asString(s.dir);
          return (
            <label class="gh-skill" key={dir}>
              <input
                type="checkbox"
                checked={!!picked[dir]}
                onChange={(e) => setPicked({ ...picked, [dir]: (e.target as HTMLInputElement).checked })}
              />
              <span>
                <b>{asString(s.name)}</b> <code>{dir || "/"}</code>
                {s.has_kernel ? (LANG === "en" ? " · " : "·") + ghT("gh.helper") : ""}
                {asString(s.description) ? <span class="ds"> {asString(s.description)}</span> : null}
              </span>
            </label>
          );
        })}
        {skills.length ? (
          <button
            type="button"
            class="solid-btn small"
            disabled={busy || !chosen.length}
            onClick={async () => {
              setBusy(true);
              try {
                const done = await api("/skills/import/github/install", {
                  method: "POST",
                  body: JSON.stringify({ scan_id: scan?.scan_id, skills: chosen }),
                });
                const summary = githubImportSummary(done.results);
                setNote({ text: ghT("gh.done", summary.ok), err: summary.failed.length > 0, lines: summary.failed });
                dropSkillsCatalog();
                refreshCustTab("skills");
              } catch (e) {
                setNote({ text: apiErrorText(e), err: true });
              }
              setBusy(false);
            }}
          >
            {ghT("gh.import")}
          </button>
        ) : null}
        {note ? (
          <div class={"ds" + (note.err ? " prof-warn" : "")} role="status">
            <div>{note.text}</div>
            {(note.lines || []).map((line) => (
              <div key={line}>{line}</div>
            ))}
          </div>
        ) : null}
      </div>
    </div>
  );
}
