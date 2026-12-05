# Literature Review Skill

Literature work, evidence first: retrieve, then write. A DOI you emit either resolves to a real paper that says what you claim or it is a fabrication, and the difference takes seconds to check — so the recipe puts verification in the tool trace rather than in a sentence of the reply, even for the papers you know cold. The sidecar queries the public scholarly APIs and checks identifiers, but what an index covers, whether a paper is flagged retracted, and whether you can reach the article at all are external conditions that change over time.

## Install

A Skill is a directory of files, so installing one is copying that directory
somewhere an agent looks. With Node 18+ and `git` on `PATH` (npm resolves a
`github:` spec through it), and nothing cloned:

```bash
npx github:PKU-YuanGroup/OpenAI4S install literature-review --target claude
```

`--target claude` writes to `~/.claude/skills`, `claude-project` to
`./.claude/skills`, `openai4s` to `<data_dir>/user-skills`, and `--dir <path>`
to anywhere you name. The resolved absolute path is printed before anything is
written there, and `--dry-run` stops at that plan. A reinstall refuses to
overwrite a copy you have edited or one it did not install, and `uninstall`
removes only the files it wrote. For a recipe included in the npm release,
`npx @pku-yuangroup/openai4s-skills install literature-review --target claude`
installs the published copy. The npm catalog can differ from this repository.

Without Node, take the directory itself — and turn it into a `.zip` if an upload
field wants one. The tarball is the whole repository (over 100 MB), and the pipe
is a POSIX shell recipe (macOS, Linux, WSL) that extracts only this directory:

```bash
curl -L https://codeload.github.com/PKU-YuanGroup/OpenAI4S/tar.gz/refs/heads/main \
  | tar -xz --strip-components=2 OpenAI4S-main/skills/literature-review
python3 -m zipfile -c literature-review.zip literature-review
```

The click-through form of that same download is the
[repository zip](https://github.com/PKU-YuanGroup/OpenAI4S/archive/main.zip),
which is also the route to take on Windows: extract it and copy
`skills/literature-review/` out
(`unzip main.zip 'OpenAI4S-main/skills/literature-review/*'` unpacks only that
directory). If you already run OpenAI4S there is nothing to install — the wheel
ships every bundled Skill, and a bundled Skill takes precedence over a
same-named copy in `<data_dir>/user-skills`. Targets, provenance, and what the
installer refuses to do:
[`tools/skills-installer/`](../../tools/skills-installer/README.md).

## Files

| File | Responsibility |
| --- | --- |
| [`SKILL.md`](SKILL.md) | Reading the request for what it actually asks, grounding every claim in a retrieved source, verifying DOIs instead of recalling them, handling retractions and the honest "no such paper" answer, synthesizing by comparison rather than summary, calibrating confidence to the evidence, placing citations inline, and the prose checks that come before saving. |
| [`kernel.py`](kernel.py) | Optional sidecar. `lr_sdk` returns a `host` handle that survives a rebind of the name in the kernel, and `litrev_contact` fetches the user's email for the polite-pool User-Agent when there is one. `litrev_get` and `litrev_head` are the bounded HTTP underneath everything else (one retry on a 429, `None` on any error), with `quote_doi_path` encoding a DOI into a request path and `crossref_year` reading the year back out. Above them: `verify_dois`, `crossref_lookup` and `search_openalex` for resolution and search, `expand_citations` for one step backward and forward on the citation graph, and `extract_dois` plus `html_decode` for pulling DOIs back out of prose. `parse_references` reads a pasted reference list (Vancouver, APA, Nature, Harvard, IEEE, BibTeX) into `{doi, title, first_author, year, raw}` entries for `verify_dois` to compare, leaving out any field it cannot read with confidence. `style_pass` is a regex lint over the finished draft, deliberately with no LLM call in it: the draft quotes retrieved third-party text, and a free-text fix hint the agent is told to apply would be an injection channel. G-95: `publisher_fulltext_url(doi)` maps an Elsevier (10.1016) or Wiley (10.1002, 10.1111) DOI to the publisher's TDM API, and `fetch_publisher_fulltext(doi)` reads it through `host.web_fetch` (Elsevier, which answers in text) or saves it with `host.web_download` (Wiley, which answers with the article PDF); the daemon adds a saved key, this code never sees it, and a refusal is reported instead of guessed around. Both API hosts are in the Skill's network list in `SKILL.md`. |

Lookup success is not full-text verification, and lookup failure is not evidence that a paper does not exist. Final claims must remain grounded in retrieved primary sources.
