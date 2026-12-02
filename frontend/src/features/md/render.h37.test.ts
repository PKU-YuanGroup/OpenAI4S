import { describe, expect, it } from "vitest";
import { renderMd } from "./render";

/** H-37: `- [x]` is a read-only checkbox in the conversation and the viewer alike. */
describe("GFM task lists (H-37)", () => {
  it("turns task items into disabled checkboxes, checked or not", () => {
    const html = renderMd(["- [x] fit the model", "- [ ] write the report", "- [X] upper case"].join("\n"));
    expect(html).toBe(
      "<ul>" +
        '<li class="md-task"><input type="checkbox" class="md-task-box" disabled checked> fit the model</li>' +
        '<li class="md-task"><input type="checkbox" class="md-task-box" disabled> write the report</li>' +
        '<li class="md-task"><input type="checkbox" class="md-task-box" disabled checked> upper case</li>' +
        "</ul>",
    );
    expect(html).not.toContain("[x]");
    expect(html).not.toContain("[ ]");
  });

  it("keeps inline markup in the task text and nests sub-tasks", () => {
    const html = renderMd(["1. [ ] **QC** `fastp`", "   - [x] trimmed"].join("\n"));
    expect(html).toContain(
      '<ol><li class="md-task"><input type="checkbox" class="md-task-box" disabled> <strong>QC</strong> <code>fastp</code>',
    );
    expect(html).toContain('<ul><li class="md-task"><input type="checkbox" class="md-task-box" disabled checked> trimmed</li></ul>');
  });

  it("leaves ordinary items and look-alikes as they were", () => {
    expect(renderMd("- plain item")).toBe("<ul><li>plain item</li></ul>");
    expect(renderMd("- [link](https://example.org) item")).toContain('<li><a href="https://example.org"');
    expect(renderMd("- [x](https://example.org)")).not.toContain("checkbox");
    expect(renderMd("- [xy] not a task")).toBe("<ul><li>[xy] not a task</li></ul>");
    expect(renderMd("[x] outside a list")).toBe("<p>[x] outside a list</p>");
  });

  it("applies to every surface, the notebook-only mode included", () => {
    expect(renderMd("- [x] done", { resources: "none" })).toContain('<input type="checkbox" class="md-task-box" disabled checked>');
    expect(renderMd("- [x] done", { math: true })).toContain("md-task");
  });

  it("escapes the task text like any list item", () => {
    const html = renderMd('- [ ] <img src=x onerror="alert(1)">');
    expect(html).toContain("&lt;img src=x onerror=&quot;alert(1)&quot;&gt;");
    expect(html).not.toMatch(/<img\b/);
  });
});
