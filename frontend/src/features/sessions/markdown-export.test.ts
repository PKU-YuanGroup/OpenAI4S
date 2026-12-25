/**
 * TEAM-12: the Markdown export reads outside the app -- one section per turn,
 * the code and output that ran, figures embedded, no links into the daemon.
 */
import { afterEach, describe, expect, it } from "vitest";

import { setArtifactsFetch } from "../artifacts/api";
import { buildSessionMarkdown, EMBED_BYTES, embedImages, listedArtifacts, markdownT, portableLinks } from "./markdown-export";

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

  it("puts each cell in its own turn, after the question and before the answer", () => {
    // As the server sends them: a message's time is ISO text, a cell's is the
    // millisecond it started at, and a cell has no `created_at`.
    const start = 1_798_170_568_000;
    const message = (role: string, content: string, ms: number) => ({ role, content, created_at: new Date(start + ms).toISOString() });
    const cell = (source: string, ms: number) => ({ source, visibility: "scientific", started_at: start + ms, finished_at: start + ms + 30 });
    const turns = buildSessionMarkdown({
      title: "Two doses",
      messages: [
        message("user", "Plot the low dose", 0),
        message("assistant", "First the data.", 150),
        message("assistant", "Now the plot.", 400),
        message("assistant", "The low dose is plotted.", 700),
        message("user", "And the high dose", 60_000),
        message("assistant", "The same again.", 60_150),
        message("assistant", "The high dose is plotted.", 60_900),
      ],
      cells: [cell("load(1)", 160), cell("plot(1)", 410), cell("load(9)", 60_160), cell("plot(9)", 60_400), cell("save(9)", 60_600)],
      images: [],
      otherArtifacts: [],
    });
    // The words and the code, without the headings and fences around them.
    expect(turns.split("\n").filter((line) => line && !/^[#`]/.test(line))).toEqual([
      "Plot the low dose", "First the data.", "load(1)", "Now the plot.", "plot(1)", "The low dose is plotted.",
      "And the high dose", "The same again.", "load(9)", "plot(9)", "save(9)", "The high dose is plotted.",
    ]);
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

  it("does not list a picture again at the end when its cell already says why it is missing", async () => {
    setArtifactsFetch(async () => new Response("{}", { status: 503 }));
    const cell = { source: "x", figures: ["plot.png"], output_artifacts: [{ filename: "plot.png", artifact_id: "a-1", version_id: "v-1" }] };
    const artifacts = [{ id: "a-1", filename: "plot.png", content_type: "image/png" }];
    const images = await embedImages({ messages: [], cells: [cell], artifacts });
    expect(images).toMatchObject([{ filename: "plot.png", missing: "unreadable" }]);
    expect(listedArtifacts(artifacts, images)).toEqual([]);
  });

  it("goes through a cell's own names once per picture, not once per pair, so a long film does not hold up the page", async () => {
    setArtifactsFetch(async () => new Response("{}", { status: 503 }));
    const frames = Array.from({ length: 90 }, (_, at) => `frame${at}.png`);
    let reads = 0;
    const film = {
      source: "draw()",
      get figures() {
        reads += 1;
        return frames;
      },
      // Drawn again without a change, the first sixty have no version of this cell.
      output_artifacts: frames.slice(60).map((filename, at) => ({ filename, artifact_id: `a-${at}`, version_id: `v-${at}` })),
    };
    const images = await embedImages({ messages: [], cells: [film], artifacts: [] });
    expect(images.map((image) => "missing" in image && image.missing)).toEqual([...Array(60).fill("unconfirmed"), ...Array(30).fill("unreadable")]);
    expect(reads).toBeLessThanOrEqual(frames.length);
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
      started_at: 1_798_170_568_000 + at,
      files_written: ["table.csv", "fig.png"],
      output_artifacts: [bound("table.csv", `v-table-${at}`), bound("fig.png", `v-${at}`)],
    });
    // Five full-size pictures, room for four; the cell that ran first is listed last.
    const images = await embedImages({ messages: [], cells: [20, 30, 40, 50, 10].map(cell), artifacts: [] });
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
