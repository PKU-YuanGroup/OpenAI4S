/**
 * TEAM-12: the Markdown export reads outside the app -- one section per turn,
 * the code and output that ran, figures embedded, no links into the daemon.
 */
import { afterEach, describe, expect, it } from "vitest";

import { setArtifactsFetch } from "../artifacts/api";
import { buildSessionMarkdown, EMBED_BYTES, embedImages, markdownT, portableLinks } from "./markdown-export";

afterEach(() => setArtifactsFetch(null));

describe("session Markdown export", () => {
  const messages = [
    { role: "user", content: "Plot 50 random points", created_at: 1000 },
    { role: "assistant", content: "Writing the data first.", created_at: 2000 },
    { role: "assistant", content: "Saving the plot.", created_at: 4000 },
    { role: "assistant", content: "Done: [scatter.png](/api/v1/artifacts/a-8b750dda8915)", created_at: 6000 },
  ];
  const cells = [
    {
      source: "import random\nrandom.seed(42)\nprint(len(pts))",
      stdout: "50\n",
      created_at: 3000,
      kernel_id: "python",
      files_written: ["points.csv"],
    },
    {
      source: "plot()",
      stdout: "",
      created_at: 5000,
      kernel_id: "python — background",
      files_written: ["scatter.png"],
    },
    { source: "host.submit_output('x')", visibility: "system", created_at: 5500 },
  ];

  const md = buildSessionMarkdown({
    title: "Random points",
    messages,
    cells,
    images: [{ cell: cells[1]!, filename: "scatter.png", artifactId: "a-1", versionId: "v-1", dataUri: "data:image/png;base64,iVBORw0KGgo=" }],
    otherArtifacts: [{ filename: "points.csv", content_type: "text/csv" }],
  });

  it("keeps one heading per turn instead of one per progress line", () => {
    expect(md.match(/^## 🤖/gm)).toHaveLength(1);
    expect(md.match(/^## 🧑/gm)).toHaveLength(1);
  });

  it("includes the code and output in the order they ran, but not the completion RPC", () => {
    const code = md.indexOf("random.seed(42)");
    expect(code).toBeGreaterThan(md.indexOf("Writing the data first."));
    expect(code).toBeLessThan(md.indexOf("Saving the plot."));
    expect(md).toContain("```python\nimport random");
    expect(md).toContain(markdownT("output") + ":\n\n```\n50\n```");
    expect(md).toContain(markdownT("background"));
    expect(md).not.toContain("submit_output");
  });

  it("embeds a figure under the cell that wrote it and leaves no in-app link", () => {
    expect(md).toContain("![scatter.png](data:image/png;base64,iVBORw0KGgo=)");
    expect(md.indexOf("![scatter.png]")).toBeLessThan(md.indexOf("Done: scatter.png"));
    expect(md).not.toContain("/api/v1/artifacts");
    expect(md).toContain("- points.csv (text/csv)");
  });

  it("bounds a long output", () => {
    const long = buildSessionMarkdown({
      title: "t",
      messages: [],
      cells: [{ source: "x", stdout: "a".repeat(5000) }],
      images: [],
      otherArtifacts: [],
    });
    expect(long).toContain(markdownT("more", 2000));
  });

  it("reduces image and file links into the daemon to their text", () => {
    expect(portableLinks("see ![fig](/api/v1/artifacts/v-1) and [data](/api/v1/artifacts/a-2) or [web](https://x.org)")).toBe(
      "see fig and data or [web](https://x.org)",
    );
  });

  it("reads only pictures, in the order the document shows their cells, so the first ones get the budget", async () => {
    const asked: string[] = [];
    setArtifactsFetch(async (url) => {
      asked.push(url);
      return new Response(new Uint8Array(EMBED_BYTES));
    });
    const bound = (filename: string, version: string) => ({ filename, artifact_id: `a-${filename}`, version_id: version, url: "" });
    const cell = (at: number) => ({
      source: `run(${at})`,
      created_at: at,
      files_written: ["table.csv", "fig.png"],
      output_artifacts: [bound("table.csv", `v-table-${at}`), bound("fig.png", `v-${at}`)],
    });
    // Five full-size pictures, room for four; the cell that ran first is listed last.
    const images = await embedImages({ messages: [], cells: [20, 30, 40, 50, 10].map(cell) });
    expect(images.map((image) => [image.cell.source, image.filename, "missing" in image ? image.missing : "shown"])).toEqual([
      ["run(10)", "fig.png", "shown"],
      ["run(20)", "fig.png", "shown"],
      ["run(30)", "fig.png", "shown"],
      ["run(40)", "fig.png", "shown"],
      ["run(50)", "fig.png", "total"],
    ]);
    expect(asked).toEqual([10, 20, 30, 40].map((at) => `/api/v1/artifacts/versions/v-${at}`));
  });
});
