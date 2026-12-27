import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { exportSession, exportSessionPackage } from "./actions";
import { packageT } from "./package";
import { hint } from "./chrome";
import { setLang } from "../../i18n/runtime";
import { sessions } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
const messages = vi.hoisted(() => ({ fetchAllMessages: vi.fn() }));
vi.mock("./messages", () => ({ ...messages, fetchRecentMessages: vi.fn() }));
vi.mock("./chrome", () => {
  const hint = vi.fn();
  const hintThroughReread = (say: () => string) => hint(say());
  const hintRefusal = (say: () => string) => hint(say(), true);
  return { hint, dropHint: vi.fn(), hintRefusal, hintThroughReread, keepLastingHint: vi.fn(), openMenu: vi.fn() };
});

// Some of these fill an export to its 16 MB of pictures: 1 s each on a CI runner, 10 s on a busy laptop.
describe("Markdown export requires confirmed reads", { timeout: 30_000 }, () => {
  const blobs: Blob[] = [];
  const clicks = vi.fn();
  beforeEach(async () => {
    resetStoreFields(); vi.mocked(hint).mockClear(); clicks.mockClear(); blobs.length = 0;
    messages.fetchAllMessages.mockReset().mockResolvedValue({ messages: [], complete: true });
    sessions.value = [{ id: "f", name: "Original session" }];
    vi.stubGlobal("document", { createElement: () => ({ click: clicks }), querySelector: () => null, querySelectorAll: () => [] });
    vi.spyOn(URL, "createObjectURL").mockImplementation((blob) => { blobs.push(blob as Blob); return "blob:export"; });
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    await setLang("en");
    vi.useFakeTimers();
  });
  afterEach(() => { vi.runOnlyPendingTimers(); vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

  /** Artifacts and the execution log are two reads (TEAM-12); a session that ran nothing has no cells. */
  const noCells = (input: unknown): Response | null =>
    String(input).endsWith("/execution-log") ? new Response('{"entries":[],"kernels":[]}') : null;

  it.each(["http", null, {}, [null], [{ filename: 42 }]])("refuses unavailable or malformed artifact rows: %j", async (body) => {
    vi.stubGlobal("fetch", async (input: unknown) => noCells(input) ?? new Response(JSON.stringify(body === "http" ? { error: "artifact read failed" } : body), { status: body === "http" ? 503 : 200 }));
    await exportSession("f");
    expect(blobs).toHaveLength(0); expect(clicks).not.toHaveBeenCalled();
    expect(hint).toHaveBeenLastCalledWith(expect.any(String), true);
  });

  it("allows a confirmed empty artifact list and preserves the truncation warning", async () => {
    messages.fetchAllMessages.mockResolvedValue({ messages: [{ role: "user", content: "recorded message" }], complete: false });
    vi.stubGlobal("fetch", async (input: unknown) => noCells(input) ?? new Response("[]"));
    await exportSession("f");
    expect(clicks).toHaveBeenCalledOnce();
    const content = await blobs[0]!.text();
    expect(content).toContain("recorded message"); expect(content).toContain("> ");
    expect(hint).toHaveBeenLastCalledWith(expect.any(String));
  });

  it("freezes the export title before asynchronous reads", async () => {
    const pending: Array<() => void> = [];
    vi.stubGlobal("fetch", (input: unknown) => new Promise<Response>((resolve) => { pending.push(() => resolve(noCells(input) ?? new Response("[]"))); }));
    const exportDone = exportSession("f");
    sessions.value = [];
    await vi.waitFor(() => expect(pending.length).toBe(2));
    pending.forEach((finish) => finish()); await exportDone;
    expect(clicks).toHaveBeenCalledOnce();
    expect(await blobs[0]!.text()).toContain("# Original session");
  });

  describe.each([
    ["en", "Export failed: this session's execution log could not be read"],
    ["zh", "导出失败：无法读取这个会话的执行日志"],
  ])("an execution log without a readable cell list (%s)", (lang, message) => {
    beforeEach(() => setLang(lang));

    it.each<[unknown]>([[{ kernels: [] }], [{ entries: null }], [{ entries: {} }], [{ entries: "none" }], [{ entries: [null] }], [{ entries: ["draw(1)"] }], [{ entries: [[]] }], [[]], [null], ["gone"]])("downloads nothing and says so: %j", async (log) => {
      const asked: string[] = [];
      vi.stubGlobal("fetch", async (input: string) => {
        if (input.endsWith("/execution-log")) return new Response(JSON.stringify(log));
        if (input.endsWith("/frames/f/artifacts")) return new Response(JSON.stringify([{ id: "a-plot", filename: "plot.png" }]));
        asked.push(input);
        return new Response("png");
      });
      await exportSession("f");
      expect([blobs.length, clicks.mock.calls.length]).toEqual([0, 0]);
      expect(hint).toHaveBeenLastCalledWith(message, true);
      expect(asked).toEqual([]);
    });
  });

  describe("and shows each cell the pictures it saved", () => {
    const MIB = 1024 * 1024;
    // 1x1 PNGs that differ only in the colour of their pixel: one file's first, second and third version.
    const RED = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC", "base64");
    const BLUE = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYPgPAAEDAQAIicLsAAAAAElFTkSuQmCC", "base64");
    const GREEN = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgaGAAAAEEAIFw9selAAAAAElFTkSuQmCC", "base64");
    const PLOT = { id: "a-plot", filename: "plot.png", content_type: "image/png", version_id: "v-two", size_bytes: 69 };

    type Answer = (init?: RequestInit) => Response | Promise<Response>;
    /** A saved picture; its length is declared only when one is given. */
    const png = (bytes: Buffer<ArrayBuffer>, length?: number): Answer => () =>
      new Response(bytes, { headers: length == null ? {} : { "Content-Length": String(length) } });
    const refused = (status: number, body: Record<string, unknown>): Answer => () =>
      new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
    /** A request the server never answers: only the reader's own deadline ends it. */
    const silent: Answer = (init) => new Promise((_resolve, reject) => {
      init?.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
    });

    /** An execution-log entry: the server's keys and values, less those the export never reads. */
    const cell = (index: number, over: Record<string, unknown> = {}) => ({
      producing_cell_id: `c-${index}`, cell_index: index, kernel_id: "python", language: "python", visibility: "scientific",
      started_at: 1_798_170_568_000 + index * 1000, finished_at: 1_798_170_568_040 + index * 1000,
      source: `draw(${index})`, stdout: `drew ${index}\n`, stderr: "", error: "", figures: [], files_written: [], output_artifacts: [], ...over,
    });
    /** What ties a cell's file to a version. The log's own `url` must never be followed. */
    const saved = (filename: string, artifact_id: unknown, version_id: unknown) =>
      ({ filename, artifact_id, version_id, url: "https://elsewhere.test/plot.png" });

    /**
     * The daemon while an export runs. A version's bytes never change; the bare
     * artifact id serves what is current, and a third version (GREEN) lands once
     * the execution log is out, before any picture is read. Returns every address
     * asked for besides the session's own reads.
     */
    function daemon(entries: unknown[], versions: Record<string, Answer> = {}, artifacts: unknown[] = [PLOT]): string[] {
      const asked: string[] = [];
      let current = png(BLUE);
      vi.stubGlobal("fetch", async (input: string, init?: RequestInit) => {
        if (input.endsWith("/frames/f/artifacts")) return new Response(JSON.stringify(artifacts));
        if (input.endsWith("/frames/f/execution-log")) {
          current = png(GREEN);
          return new Response(JSON.stringify({ entries, kernels: ["python"] }));
        }
        asked.push(input);
        const version = /\/artifacts\/versions\/([^/]+)$/.exec(input)?.[1];
        const answer = version == null ? current : versions[version] ?? refused(404, { error: "artifact not found" });
        return answer(init);
      });
      return asked;
    }
    const at = (version: string): string => `/api/v1/artifacts/versions/${version}`;

    async function exported(): Promise<string> {
      await exportSession("f");
      expect(clicks).toHaveBeenCalledOnce();
      return blobs[0]!.text();
    }
    /** What stands under each cell's heading, in order. */
    const cells = (md: string): string[] =>
      md.split(/^### (?=Code · cell|代码 · 单元)/m).slice(1).map((part) => part.split(/^## /m)[0]!);
    const tail = (md: string): string => md.split(/^## (?:Artifacts|产物)\n\n/m)[1] ?? "";
    /** Every embedded picture, decoded from the document and named after the PNG whose bytes it has. */
    const pictures = (md: string): string[] =>
      [...md.matchAll(/\]\(data:image\/[a-z+]+;base64,([A-Za-z0-9+/=]*)\)/g)].map((match) => {
        const bytes = Buffer.from(match[1]!, "base64");
        const known = Object.entries({ RED, BLUE, GREEN }).find(([, png]) => bytes.equals(png));
        return known ? known[0] : `${bytes.length / MIB} MiB`;
      });

    it("gives two cells that saved the same name their own version, never the one saved meanwhile", async () => {
      const asked = daemon([
        cell(1, { figures: ["plot.png"], output_artifacts: [saved("plot.png", "a-plot", "v-one")] }),
        cell(2, { files_written: ["plot.png"], output_artifacts: [saved("plot.png", "a-plot", "v-two")] }),
      ], { "v-one": png(RED), "v-two": png(BLUE), "v-three": png(GREEN) });
      const md = await exported();
      const [first = "", second = ""] = cells(md);
      expect(first).toContain("draw(1)"); expect(second).toContain("draw(2)");
      expect(pictures(first)).toEqual(["RED"]);
      expect(pictures(second)).toEqual(["BLUE"]);
      expect(pictures(md)).toHaveLength(2);
      expect(first).toContain("\n\nplot.png (version v-one)\n");
      expect(second).toContain("\n\nplot.png (version v-two)\n");
      expect(asked).toEqual([at("v-one"), at("v-two")]);
    });

    it("tells same-named files in different folders apart, and never matches by the bare name", async () => {
      const asked = daemon([
        cell(1, {
          files_written: ["dose/plot.png", "time/plot.png", "plot.png"],
          output_artifacts: [saved("time/plot.png", "a-time", "v-time"), saved("dose/plot.png", "a-dose", "v-dose")],
        }),
      ], { "v-dose": png(RED), "v-time": png(BLUE) });
      const md = await exported();
      expect(pictures(md)).toEqual(["RED", "BLUE"]);
      expect(md).toMatch(/!\[dose\/plot\.png\][^\n]+\n\ndose\/plot\.png \(version v-dose\)\n\n!\[time\/plot\.png\][^\n]+\n\ntime\/plot\.png \(version v-time\)\n/);
      expect(md).toContain("- plot.png — not shown: the execution log does not say which version this cell saved\n");
      expect(asked).toEqual([at("v-dose"), at("v-time")]);
    });

    it("judges a saved picture by its own name and bytes, not by what the file has become since", async () => {
      const asked = daemon([
        cell(1, { figures: ["plot.png"], output_artifacts: [saved("plot.png", "a-plot", "v-one")] }),
      ], { "v-one": png(RED) }, [{ ...PLOT, content_type: "image/svg+xml", size_bytes: 50 * MIB }]);
      const md = await exported();
      expect(pictures(md)).toEqual(["RED"]);
      expect(md).toContain("![plot.png](data:image/png;base64,");
      expect(tail(md)).toBe("");
      expect(asked).toEqual([at("v-one")]);
    });

    it("shows a picture once per cell, however many of the cell's lists name it", async () => {
      const binding = saved("plot.png", "a-plot", "v-one");
      const asked = daemon([
        cell(1, { figures: ["plot.png"], files_written: ["plot.png", "plot.png"], output_artifacts: [binding, { ...binding }] }),
        // The binding alone is evidence too: a record may list the file nowhere else.
        cell(2, { output_artifacts: [saved("plot.png", "a-plot", "v-two")] }),
      ], { "v-one": png(RED), "v-two": png(BLUE) });
      const md = await exported();
      expect(cells(md).map(pictures)).toEqual([["RED"], ["BLUE"]]);
      expect(md.match(/version v-one/g)).toHaveLength(1);
      expect(asked).toEqual([at("v-one"), at("v-two")]);
    });

    // The server guesses a file's type by its name. A title gives none, unless the cell that saved the file also wrote it.
    it.each([["image/png"], [null]])("shows a picture saved under a title, as the kind of image its own bytes are (listed as %s)", async (type) => {
      const kinds: Record<string, Buffer<ArrayBuffer>> = {
        "image/png": RED,
        "image/jpeg": Buffer.from("ffd8ffe000104a464946", "hex"),
        "image/gif": Buffer.from("GIF89a\u0001"),
        "image/webp": Buffer.from("RIFF\u0010\u0000\u0000\u0000WEBPVP8 "),
        "image/svg+xml": Buffer.from('<?xml version="1.0"?>\n<!-- drawn by R -->\n<svg xmlns="http://www.w3.org/2000/svg"/>'),
      };
      const versions = Object.keys(kinds).map((_kind, index) => `v-${index}`);
      const asked = daemon([
        ...versions.map((version, index) => cell(index + 1, { files_written: ["s1.png"], output_artifacts: [saved("Dose response", "a-dose", version)] })),
        // Its artifact is an image by now. The versions these cells saved were a table and a page.
        cell(8, { files_written: ["raw"], output_artifacts: [saved("raw", "a-raw", "v-table")] }),
        cell(9, { files_written: ["raw"], output_artifacts: [saved("raw", "a-raw", "v-page")] }),
        // Files whose type nobody knows, but that are no pictures by their names.
        cell(10, { output_artifacts: [saved("v1.2/counts.h5ad", "a-counts", "v-counts"), saved("fit.Rds", "a-fit", "v-fit"), saved("notes", "a-notes", "v-notes")] }),
      ], { ...Object.fromEntries(Object.values(kinds).map((bytes, index) => [`v-${index}`, png(bytes)])), "v-table": png(Buffer.from("dose,count\n1,2\n")), "v-page": png(Buffer.from("<!doctype html>\n<p>dose</p>")) }, [
        { id: "a-dose", filename: "Dose response", content_type: type }, { id: "a-raw", filename: "raw", content_type: type },
        { id: "a-counts", filename: "v1.2/counts.h5ad", content_type: null }, { id: "a-fit", filename: "fit.Rds", content_type: null },
        { id: "a-notes", filename: "notes", content_type: "text/plain" },
      ]);
      const md = await exported();
      expect([...md.matchAll(/!\[Dose response\]\(data:([^;]+);base64,([^)]*)\)/g)].map((match) => [match[1], match[2]]))
        .toEqual(Object.entries(kinds).map(([kind, bytes]) => [kind, bytes.toString("base64")]));
      expect(cells(md)[0]).toContain("\n\nDose response (version v-0)\n");
      expect(cells(md)).toHaveLength(8);
      expect(cells(md).slice(5).join("")).not.toMatch(/\(version|not shown|data:/);
      expect(tail(md)).toBe("- raw\n- v1.2/counts.h5ad\n- fit.Rds\n- notes (text/plain)\n\n");
      expect(asked).toEqual([...versions, "v-table", "v-page"].map(at));
    });

    it.each([
      ["cannot be read", null, refused(503, { error: "busy" }), "this version could not be read just now; export again later"],
      ["is a picture over the limit", "image/png", png(Buffer.alloc(4 * MIB + 1)), "it is over the 4.0 MB limit for one image; it is in the session's artifacts"],
    ])("says why a file saved under a title is not shown when its version %s", async (_why, content_type, answer, reason) => {
      const title = "Effect at 0.5";
      daemon([cell(1, { output_artifacts: [saved(title, "a-effect", "v-one")] })], { "v-one": answer }, [{ id: "a-effect", filename: title, content_type }]);
      const md = await exported();
      expect(cells(md)[0]).toContain(`\n- ${title} (version v-one) — not shown: ${reason}\n`);
      expect(tail(md)).toBe("");
    });

    it("shows a picture whose title ends in the number of a figure", async () => {
      const titles = ["Fig.1A", "Fig.1b", "Fig.S2", "Figure 3.", "plot v1.2"];
      daemon(
        titles.map((title, index) => cell(index + 1, { output_artifacts: [saved(title, `a-${index}`, `v-${index}`)] })),
        Object.fromEntries(titles.map((_title, index) => [`v-${index}`, png(RED)])),
        titles.map((filename, index) => ({ id: `a-${index}`, filename, content_type: null })),
      );
      const md = await exported();
      expect(cells(md).map(pictures)).toEqual(titles.map(() => ["RED"]));
      expect(tail(md)).toBe("");
    });

    // Nobody knows what such a file is until it has been read, and a limit for images can keep it from being read.
    it.each([
      ["is read", 1, 0],
      ["is over the limit for one image", 400_000, 0],
      ["comes once the images have used up the room", 1, 4],
    ])("does not take a table saved under a title for a picture when it %s", async (_when, rows, images) => {
      const table = cell(images ? 5 : 0, { figures: ["plot.png"], output_artifacts: [saved("Raw counts", "a-raw", "v-table")] });
      const plots = [1, 2, 3, 4].map((n) => cell(n, { figures: ["plot.png"], output_artifacts: [saved("plot.png", "a-plot", `v-${n}`)] }));
      const whole = png(Buffer.alloc(4 * MIB));
      daemon([table, ...plots], {
        "v-1": whole, "v-2": whole, "v-3": whole, "v-4": whole, "v-table": png(Buffer.from("dose,count\n1,2\n".repeat(rows))),
      }, [PLOT, { id: "a-raw", filename: "Raw counts", content_type: null }]);
      const md = await exported();
      // Whether it was read or not, it takes no room from the images.
      expect(pictures(md)).toEqual(["4 MiB", "4 MiB", "4 MiB", "4 MiB"]);
      expect(cells(md)[images]).toContain("\n- plot.png — not shown: the execution log does not say which version this cell saved\n");
      expect(cells(md)[images]).not.toContain("Raw counts");
      expect(tail(md)).toBe("- Raw counts\n\n");
    });

    // The list at the end leaves out a file that the document has already, so only its cell can say what became of a version.
    it.each([
      ["the first is over the limit", png(Buffer.alloc(4 * MIB + 1)), png(RED), "it is over the 4.0 MB limit for one image; it is in the session's artifacts", null],
      ["the second is over the limit", png(RED), png(Buffer.alloc(4 * MIB + 1)), null, "it is over the 4.0 MB limit for one image; it is in the session's artifacts"],
      ["one cannot be read and the other is over the limit", refused(503, { error: "busy" }), png(Buffer.alloc(4 * MIB + 1)),
        "this version could not be read just now; export again later", "it is over the 4.0 MB limit for one image; it is in the session's artifacts"],
    ])("says what became of each version of a picture saved twice under a title when %s", async (_when, one, two, ...reasons) => {
      daemon([1, 2].map((n) => cell(n, { figures: ["km.png"], output_artifacts: [saved("Kaplan-Meier", "a-km", `v-${n}`)] })),
        { "v-1": one, "v-2": two }, [{ id: "a-km", filename: "Kaplan-Meier", content_type: null }]);
      const md = await exported();
      reasons.forEach((reason, index) => {
        if (reason) expect(cells(md)[index]).toContain(`\n- Kaplan-Meier (version v-${index + 1}) — not shown: ${reason}\n`);
        else expect(pictures(cells(md)[index]!)).toEqual(["RED"]);
        expect(cells(md)[index]).toContain("\n- km.png — not shown under this name; it may be another image of this cell");
      });
      expect(tail(md)).toBe("");
    });

    it("says that the room is gone of a picture saved under a title, but not of a table", async () => {
      const whole = png(Buffer.alloc(4 * MIB));
      const titled = (version: string, table = "v-table") => ({ output_artifacts: [saved("Dose response", "a-dose", version), saved("raw", "a-raw", table)] });
      const asked = daemon([
        cell(1, titled("v-red")), cell(2, titled("v-red", "v-blue")),
        ...["v-a", "v-b", "v-c", "v-rest"].map((version, index) => cell(3 + index, { output_artifacts: [saved("plot.png", "a-plot", version)] })),
        cell(7, titled("v-red")), cell(8, titled("v-late")),
      ], {
        "v-red": png(RED), "v-blue": png(BLUE), "v-table": png(Buffer.from("dose,count\n1,2\n")),
        "v-a": whole, "v-b": whole, "v-c": whole, "v-rest": png(Buffer.alloc(4 * MIB - 2 * RED.length - BLUE.length)),
      }, [PLOT, { id: "a-dose", filename: "Dose response", content_type: null }, { id: "a-raw", filename: "raw", content_type: null }]);
      const md = await exported();
      expect(cells(md).map(pictures).slice(0, 2)).toEqual([["RED"], ["RED", "BLUE"]]);
      const noRoom = "not shown: one export holds up to 16.0 MB of images and has no room left for this one; it is in the session's artifacts";
      expect(md.match(/^- .*$/gm)).toEqual([`- Dose response (version v-red) — ${noRoom}`, `- Dose response (version v-late) — ${noRoom}`]);
      expect(asked).toEqual(["v-red", "v-table", "v-blue", "v-a", "v-b", "v-c", "v-rest"].map(at));
    });

    it("shows a version once under a cell whose log lists it under two names, and counts it once", async () => {
      const whole = png(Buffer.alloc(4 * MIB));
      const asked = daemon([1, 2, 3, 4].map((n) => cell(n, {
        files_written: [`dose/${n}.png`],
        output_artifacts: [saved(`${n}.png`, `a-${n}`, `v-${n}`), saved(`dose/${n}.png`, `a-${n}`, `v-${n}`)],
      })), { "v-1": whole, "v-2": whole, "v-3": whole, "v-4": whole });
      const md = await exported();
      expect(cells(md).map(pictures)).toEqual([["4 MiB"], ["4 MiB"], ["4 MiB"], ["4 MiB"]]);
      expect(md.match(/^.*\(version .*$/gm)).toEqual([1, 2, 3, 4].map((n) => `dose/${n}.png (version v-${n})`));
      expect(md).not.toContain("not shown");
      expect(asked).toEqual([1, 2, 3, 4].map((n) => at(`v-${n}`)));
    });

    it("waits for a picture that is still arriving, however long the whole of it takes", async () => {
      let sent = 0;
      const slow = new ReadableStream<Uint8Array<ArrayBuffer>>({
        async pull(controller) {
          await new Promise((resolve) => setTimeout(resolve, 10_000));
          controller.enqueue(new Uint8Array(RED.subarray(sent, sent + 23))); sent += 23;
          if (sent >= RED.length) controller.close();
        },
      });
      const asked = daemon([cell(1, { figures: ["plot.png"], output_artifacts: [saved("plot.png", "a-plot", "v-one")] })], { "v-one": () => new Response(slow) });
      const done = exported();
      await vi.waitFor(() => expect(asked).toEqual([at("v-one")]));
      await vi.advanceTimersByTimeAsync(30_000);
      expect(pictures(await done)).toEqual(["RED"]);
      expect(sent).toBe(RED.length);
    });

    describe.each([
      ["en", {
        renamed: (name: string) => `- ${name} — not shown under this name; it may be another image of this cell, whose file was saved or renamed under another name`,
        unconfirmed: "- plot.png — not shown: the execution log does not say which version this cell saved",
        legend: "> Each image is the version its cell saved. Its name can differ from the one in the code if the file was renamed later.",
      }],
      ["zh", {
        renamed: (name: string) => `- ${name} — 此名称下未附图；它可能是这个单元的另一张图，以其他名称保存或后来改过名`,
        unconfirmed: "- plot.png — 未附图：执行日志没有写明这个单元保存的是哪个版本",
        legend: "> 每张图都是对应单元保存的版本。文件后来改过名时，图名可能与代码里的不同。",
      }],
    ] as const)("when the log lists a cell's picture under another name (%s)", (lang, say) => {
      beforeEach(() => setLang(lang));
      const versions = { "v-one": png(RED), "v-two": png(BLUE) };

      it("does not say that the version is unknown above the picture itself", async () => {
        daemon([cell(1, { files_written: ["figures/plot.png"], output_artifacts: [saved("plot.png", "a-plot", "v-one")] })], versions);
        const [first = ""] = cells(await exported());
        expect(first).toContain(`\n${say.renamed("figures/plot.png")}\n\n![plot.png](data:image/png;base64,`);
        expect(first).not.toContain(say.unconfirmed.split(" — ")[1]);
        expect(pictures(first)).toEqual(["RED"]);
      });

      it("does not say so either when that picture cannot be read just now", async () => {
        daemon([cell(1, { files_written: ["figures/plot.png"], output_artifacts: [saved("plot.png", "a-plot", "v-one")] })], { "v-one": refused(503, { error: "busy" }) });
        expect(cells(await exported())[0]).toContain(`\n${say.renamed("figures/plot.png")}\n`);
      });

      it("points past two renames that gave one picture the other's old name", async () => {
        // plot.png is now old.png, and plot_v2.png has become plot.png.
        daemon([cell(1, { files_written: ["plot.png", "plot2.png"], output_artifacts: [saved("old.png", "a-1", "v-one"), saved("plot.png", "a-2", "v-two")] })], versions);
        const md = await exported();
        expect(cells(md).map(pictures)).toEqual([["BLUE", "RED"]]);
        expect(md).toContain(`\n${say.renamed("plot2.png")}\n`);
        expect(md.split(say.legend)).toHaveLength(2);
        expect(md.indexOf(say.legend)).toBeLessThan(md.indexOf("draw(1)"));
      });

      it("still says that the version is unknown where the log has this very name twice, or no other picture", async () => {
        daemon([
          cell(1, { files_written: ["plot.png"], output_artifacts: [saved("plot.png", "a-plot", "v-one"), saved("plot.png", "a-plot", "v-two"), saved("other.png", "a-2", "v-two")] }),
          cell(2, { files_written: ["plot.png", "seen.png"], output_artifacts: [saved("seen.png", "a-3", "v-one"), saved("table.csv", "a-4", "v-9")] }),
          cell(3, { files_written: ["plot.png"] }),
          // The other name belongs to a picture that stands here under its own.
          cell(4, { files_written: ["plot.png", "d/seen.png"], output_artifacts: [saved("seen.png", "a-3", "v-one"), saved("d/seen.png", "a-3", "v-one")] }),
          // The other name has no picture either: two versions of it are on record.
          cell(5, { files_written: ["plot.png"], output_artifacts: [saved("other.png", "a-2", "v-one"), saved("other.png", "a-2", "v-two")] }),
        ], versions);
        const parts = cells(await exported());
        expect(parts.map((part) => part.includes(`\n${say.unconfirmed}\n`))).toEqual([true, true, true, true, true]);
        expect(parts.join("")).not.toContain(say.renamed("plot.png"));
      });

      it("explains the names only where an image stands", async () => {
        daemon([cell(1, { files_written: ["plot.png"] })], versions);
        expect(await exported()).not.toContain(say.legend);
      });
    });

    describe.each([
      ["en", {
        unconfirmed: "- plot.png — not shown: the execution log does not say which version this cell saved",
        snapshot: "- plot.png (version v-one) — not shown: the saved copy of this version is not available",
        unreadable: "- plot.png (version v-one) — not shown: this version could not be read just now; export again later",
        tooLarge: "- plot.png (version v-one) — not shown: it is over the 4.0 MB limit for one image; it is in the session's artifacts",
        total: "- plot.png (version v-late) — not shown: one export holds up to 16.0 MB of images and has no room left for this one; it is in the session's artifacts",
        shown: "\n\nplot.png (version v-two)\n",
      }],
      ["zh", {
        unconfirmed: "- plot.png — 未附图：执行日志没有写明这个单元保存的是哪个版本",
        snapshot: "- plot.png（版本 v-one） — 未附图：这个版本保存的副本不可用",
        unreadable: "- plot.png（版本 v-one） — 未附图：这个版本暂时无法读取，请稍后重新导出",
        tooLarge: "- plot.png（版本 v-one） — 未附图：超过单张图片 4.0 MB 的上限，见会话产物",
        total: "- plot.png（版本 v-late） — 未附图：一次导出最多内嵌 16.0 MB 图片，剩余空间放不下这一张，见会话产物",
        shown: "\n\nplot.png（版本 v-two）\n",
      }],
    ] as const)("says why a picture is missing (%s)", (lang, say) => {
      beforeEach(() => setLang(lang));

      /** The first cell's picture is missing for one reason; the second cell's still shows. */
      function expectReason(md: string, reason: string): void {
        const [first = "", second = ""] = cells(md);
        expect(pictures(first)).toEqual([]);
        expect(first).toContain(`\n${reason}\n`);
        expect(first).toContain("draw(1)"); expect(first).toContain("drew 1");
        expect(pictures(second)).toEqual(["BLUE"]);
        expect(second).toContain(say.shown);
      }
      const good = cell(2, { figures: ["plot.png"], output_artifacts: [saved("plot.png", "a-plot", "v-two")] });

      it.each<[string, unknown]>([
        ["an older log without bindings", undefined],
        ["no binding for the file", []],
        ["bindings that are not a list", { filename: "plot.png", artifact_id: "a-plot", version_id: "v-one" }],
        ["a binding that names no file, and an empty one", [{ artifact_id: "a-plot", version_id: "v-one" }, null]],
        ["two versions of one file", [saved("plot.png", "a-plot", "v-one"), saved("plot.png", "a-plot", "v-two")]],
        ["one version id under two artifacts", [saved("plot.png", "a-plot", "v-one"), saved("plot.png", "a-copy", "v-one")]],
        ["an empty version id", [saved("plot.png", "a-plot", "")]],
        ["an empty artifact id", [saved("plot.png", "", "v-one")]],
        ["ids that are not text", [saved("plot.png", null, 7)]],
        ["a version id that climbs out of the route", [saved("plot.png", "a-plot", "../a-plot")]],
        ["a version id with a second path in it", [saved("plot.png", "a-plot", "v-one/../../a-plot")]],
        ["a version id the server never issues", [saved("plot.png", "a-plot", "latest")]],
      ])("which version is unknown: %s", async (_name, output_artifacts) => {
        const asked = daemon([cell(1, { figures: ["plot.png"], output_artifacts }), good], { "v-one": png(RED), "v-two": png(BLUE) });
        expectReason(await exported(), say.unconfirmed);
        expect(asked).toEqual([at("v-two")]);
      });

      it.each<[string, Answer, "snapshot" | "unreadable" | "tooLarge"]>([
        ["404 with the snapshot code", refused(404, { error: "saved bytes are missing", code: "artifact_version_unavailable" }), "snapshot"],
        ["404 without a code", refused(404, { error: "artifact not found" }), "snapshot"],
        ["the snapshot code under another status", refused(410, { error: "saved bytes are missing", code: "artifact_version_unavailable" }), "snapshot"],
        ["503", refused(503, { error: "staging failed", code: "artifact_read_staging_failed" }), "unreadable"],
        ["500 without a body", () => new Response(null, { status: 500 }), "unreadable"],
        ["a dropped connection", () => Promise.reject(new TypeError("Failed to fetch")), "unreadable"],
        ["over the limit for one image, declared", png(Buffer.alloc(4 * MIB + 1), 4 * MIB + 1), "tooLarge"],
        ["over the limit for one image, undeclared", png(Buffer.alloc(4 * MIB + 1)), "tooLarge"],
      ])("%s", async (_name, answer, reason) => {
        const asked = daemon([cell(1, { figures: ["plot.png"], output_artifacts: [saved("plot.png", "a-plot", "v-one")] }), good], { "v-one": answer, "v-two": png(BLUE) });
        expectReason(await exported(), say[reason]);
        // One try each, and never the artifact's current bytes instead.
        expect(asked).toEqual([at("v-one"), at("v-two")]);
      });

      it("a server that never answers", async () => {
        const asked = daemon([cell(1, { figures: ["plot.png"], output_artifacts: [saved("plot.png", "a-plot", "v-one")] }), good], { "v-one": silent, "v-two": png(BLUE) });
        const done = exported();
        await vi.waitFor(() => expect(asked).toEqual([at("v-one")]));
        await vi.advanceTimersByTimeAsync(15_000);
        expectReason(await done, say.unreadable);
        expect(asked).toEqual([at("v-one"), at("v-two")]);
      });

      it("asks once for a version that two cells saved, also when it could not be read", async () => {
        let tries = 0;
        const asked = daemon(
          [1, 2].map((index) => cell(index, { figures: ["plot.png"], output_artifacts: [saved("plot.png", "a-plot", "v-one")] })),
          { "v-one": () => (++tries === 1 ? new Response(null, { status: 503 }) : png(RED)()) },
        );
        const parts = cells(await exported());
        expect(parts.map(pictures)).toEqual([[], []]);
        expect(parts.filter((part) => part.includes(`\n${say.unreadable}\n`))).toHaveLength(2);
        expect(asked).toEqual([at("v-one")]);
      });

      it("the images already in the file take up the whole export, counted at every place they stand", async () => {
        const asked = daemon(
          ["v-one", "v-one", "v-one", "v-one", "v-one", "v-late"].map((version, index) => cell(index + 1, { figures: ["plot.png"], output_artifacts: [saved("plot.png", "a-plot", version)] })),
          { "v-one": png(Buffer.alloc(4 * MIB)), "v-late": png(RED) },
        );
        const parts = cells(await exported());
        expect(parts.map(pictures)).toEqual([["4 MiB"], ["4 MiB"], ["4 MiB"], ["4 MiB"], [], []]);
        expect(parts[4]).toContain(`\n${say.total.replace("v-late", "v-one")}\n`);
        expect(parts[5]).toContain(`\n${say.total}\n`);
        // Read once for four places; nothing left means nothing more is asked for.
        expect(asked).toEqual([at("v-one")]);
      });
    });

    it.each([["declared", true], ["undeclared", false]])("reads no further than the room left (%s length), and still fits a smaller picture after", async (_name, declared) => {
      const sized = (size: number): Answer => png(Buffer.alloc(size), declared ? size : undefined);
      const bound = (version: string) => ({ figures: ["plot.png"], output_artifacts: [saved("plot.png", "a-plot", version)] });
      let sent = 0;
      let stopped = false;
      const long = new ReadableStream<Uint8Array<ArrayBuffer>>({
        pull(controller) { sent += MIB / 4; controller.enqueue(new Uint8Array(MIB / 4)); if (sent >= 3 * MIB) controller.close(); },
        cancel() { stopped = true; },
      });
      const asked = daemon(
        ["v-a", "v-b", "v-c", "v-d", "v-late", "v-huge", "v-small", "v-late"].map((version, index) => cell(index + 1, bound(version))),
        { "v-a": sized(4 * MIB), "v-b": sized(4 * MIB), "v-c": sized(4 * MIB), "v-d": sized(3 * MIB), "v-huge": sized(5 * MIB), "v-small": sized(MIB),
          "v-late": () => new Response(long, { headers: declared ? { "Content-Length": String(3 * MIB) } : {} }) },
      );
      const parts = cells(await exported());
      expect(parts.map(pictures)).toEqual([["4 MiB"], ["4 MiB"], ["4 MiB"], ["3 MiB"], [], [], ["1 MiB"], []]);
      const full = "not shown: one export holds up to 16.0 MB of images and has no room left for this one;";
      expect(parts[4]).toContain(`(version v-late) — ${full}`); expect(parts[7]).toContain(`(version v-late) — ${full}`);
      // Only a declared length can say that it would not have fitted anywhere.
      expect(parts[5]).toContain(`(version v-huge) — ${declared ? "not shown: it is over the 4.0 MB limit for one image;" : full}`);
      expect(asked).toEqual(["v-a", "v-b", "v-c", "v-d", "v-late", "v-huge", "v-small"].map(at));
      // 1 MiB was left: the 3 MiB version was abandoned there, not downloaded and dropped.
      expect(stopped).toBe(true);
      expect(sent).toBeLessThanOrEqual(1.5 * MIB);
    });

    it("leaves a system cell and its picture out, and only names what no shown cell is confirmed to have saved", async () => {
      const asked = daemon([
        cell(1, { figures: ["plot.png"], output_artifacts: [saved("plot.png", "a-plot", "v-one")] }),
        cell(2, { source: "host.submit_output('x')", visibility: "system", figures: ["check.png"], output_artifacts: [saved("check.png", "a-check", "v-check")] }),
        cell(3, { figures: ["old.png"], output_artifacts: [] }),
      ], { "v-one": png(RED), "v-check": png(BLUE) }, [
        PLOT,
        { id: "a-check", filename: "check.png", content_type: "image/png" },
        { id: "a-table", filename: "table.csv", content_type: "text/csv" },
        { id: "a-old", filename: "old.png", content_type: "image/png" },
        { id: "a-scan", filename: "scan", content_type: "image/jpeg" },
      ]);
      const md = await exported();
      expect(pictures(md)).toEqual(["RED"]);
      expect(md).not.toContain("submit_output"); expect(md).not.toContain("v-check");
      expect(tail(md)).toBe("- check.png\n- old.png\n- scan\n- table.csv (text/csv)\n\n");
      expect(asked).toEqual([at("v-one")]);
    });

    it("exports a session whose cell list is empty, its pictures by name only", async () => {
      messages.fetchAllMessages.mockResolvedValue({ messages: [{ role: "user", content: "recorded message" }], complete: true });
      const asked = daemon([]);
      const md = await exported();
      expect(md).toContain("recorded message");
      expect(pictures(md)).toEqual([]);
      expect(tail(md)).toBe("- plot.png\n\n");
      expect(asked).toEqual([]);
    });

    it("writes a file name as text, whatever Markdown it spells", async () => {
      const odd = "fit [a](b) *c* _d_ `e` <f> ~~g~~ $h$ &lt;\\i\n# j.png";
      const text = "fit \\[a\\](b) \\*c\\* \\_d\\_ \\`e\\` \\<f\\> \\~\\~g\\~\\~ \\$h\\$ \\&lt;\\\\i # j.png";
      daemon([
        cell(1, { figures: [odd], output_artifacts: [saved(odd, "a-odd", "v-one")] }),
        cell(2, { figures: [odd] }),
      ], { "v-one": png(RED) }, [{ id: "a-odd", filename: odd, content_type: "image/png" }, { id: "a-list", filename: "1. *raw*.csv", content_type: "text/csv" }, { id: "a-one", filename: "1.png" }]);
      const md = await exported();
      const [first = "", second = ""] = cells(md);
      expect(first).toContain(`\n\n![${text}](data:image/png;base64,${RED.toString("base64")})\n\n${text} (version v-one)\n`);
      expect(second).toContain(`\n- ${text} — not shown: `);
      expect(tail(md)).toBe("- 1.png\n- 1\\. \\*raw\\*.csv (text/csv)\n\n");
    });
  });
});

describe("session package export says what it left as written (EXP-1)", () => {
  const clicks = vi.fn();
  beforeEach(() => {
    vi.mocked(hint).mockClear(); clicks.mockClear();
    vi.stubGlobal("document", {
      createElement: () => ({ click: clicks, remove: () => {} }),
      body: { appendChild: () => {} },
      querySelector: () => null,
    });
    vi.spyOn(URL, "createObjectURL").mockImplementation(() => "blob:package");
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    vi.useFakeTimers();
  });
  afterEach(() => { vi.runOnlyPendingTimers(); vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

  it("names the count of local paths left in the package", async () => {
    vi.stubGlobal("fetch", async () => new Response("zip", { headers: { "X-OpenAI4S-Local-Paths-Left": "3" } }));
    await exportSessionPackage("f", { name: "Plate 3" });
    expect(clicks).toHaveBeenCalledOnce();
    // Lane E's saved-size line, carrying EXP-1's count of paths left as written.
    expect(hint).toHaveBeenLastCalledWith(packageT("exportedPackageLeft", "3 B", 3));
  });

  it("says plainly when nothing was left, and shows a refusal instead of saving it", async () => {
    vi.stubGlobal("fetch", async () => new Response("zip", { headers: { "X-OpenAI4S-Local-Paths-Left": "0" } }));
    await exportSessionPackage("f");
    expect(hint).toHaveBeenLastCalledWith(packageT("exportedPackage", "3 B"));
    clicks.mockClear();
    vi.stubGlobal("fetch", async () => new Response(JSON.stringify({ error: "revert awaiting recovery" }), { status: 409 }));
    await exportSessionPackage("f");
    expect(clicks).not.toHaveBeenCalled();
    expect(hint).toHaveBeenLastCalledWith(expect.stringContaining("revert awaiting recovery"), true);
  });
});
