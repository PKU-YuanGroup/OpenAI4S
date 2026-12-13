# Standard-library reference: hand-written sources

[中文说明](README_zh.md)

The reference published at openai4s.org/std/ documents the `host` library a
Python cell calls, the native JSON tools, the `openai4s` commands and the
`OPENAI4S_*` variables. Every signature, description, tool schema and command
option in it is read from the package by
[`scripts/build_std_book.py`](../../scripts/build_std_book.py) when the site is
built. This directory holds only what a person has to write.

```bash
uv run python scripts/build_std_book.py --out /tmp/std   # build the site
uv run python scripts/build_std_book.py --check          # what tests/test_std_book.py runs
```

## Files

| File | Purpose |
| --- | --- |
| `book.json` | Structure: the groups the `host` functions are listed under, the order of the namespaces, which SDK classes are documented as types and under what public name, and the titles of the tool groups in both languages. A new `host` function has to be added to a group here. |
| `zh.md` | The Chinese text of every item, one `## <id>` section each. The `<!-- en: … -->` line under a heading is a digest of the English description the section was written from. |
| `examples.md` | The examples, one `## <id>` section each, shown on both the English and the Chinese page. Every `host` function and namespace needs one. |
| `index.md` | The book's front page, in English. |
| `index_zh.md` | The book's front page, in Chinese. |
| `host.md` | Introduction to the `host` chapter: calling convention, control-plane names, completion. |
| `host_zh.md` | Chinese counterpart of `host.md`. |
| `tools.md` | Introduction to the native-tools chapter: tools and cells, groups, how to read a tool page. |
| `tools_zh.md` | Chinese counterpart of `tools.md`. |
| `cli.md` | Introduction to the command-line chapter. |
| `cli_zh.md` | Chinese counterpart of `cli.md`. |
| `config.md` | Introduction to the configuration chapter: how a value is found, and what the generated table does and does not say. |
| `config_zh.md` | Chinese counterpart of `config.md`. |
| `std.css` | The site's stylesheet: one file, light and dark, no webfonts. |
| `std.js` | Search, theme and language switches, sidebar and copy buttons. No dependencies. |

## Keeping it current

`--check` fails, and names the item, when:

- a `host` function is in no group of `book.json`, or a group lists one that is gone;
- an SDK class is neither listed as a type nor as internal;
- an item has no section in `zh.md`, or its section was written from English that has since changed;
- a section of `zh.md` or `examples.md` matches no item;
- a `host` function or namespace has no example, or an example calls something with arguments its signature does not accept;
- a chapter is missing in one language, links to a page that does not exist, or the two languages' headings differ.

After changing a docstring, update the item's section in `zh.md` and run
`scripts/build_std_book.py --restamp <id>`. The stamp is a statement that a
person compared the two texts; `--restamp all` exists for a mechanical change
to the digest and should not be used to silence the check.

Markdown here is a subset: paragraphs, `- ` lists, inline code, fenced code,
and in the chapter files also headings, tables, block quotes, bold and links.
A link whose target is `std:` followed by an item id or a chapter name
(`std:host.llm`, `std:tools`) points at that item's or chapter's page.
