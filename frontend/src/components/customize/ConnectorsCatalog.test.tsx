import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, describe, expect, it } from "vitest";
import { setLang } from "../../i18n/runtime";
import { scienceSourceDescription } from "../../features/customize/copy";
import { directoryStatusText, scienceSourcesState } from "./ConnectorsTab";

// Lane VM: what Settings -> Connectors lists beside the MCP connector rows.

const REPO = join(dirname(fileURLToPath(import.meta.url)), "..", "..", "..", "..");

afterEach(async () => {
  await setLang("en");
});

describe("the built-in science sources (G-115)", () => {
  it("reads the route's rows and the server switch's variable", () => {
    const state = scienceSourcesState({
      sources: [{ id: "pubmed", label: "PubMed", status: "on", enabled: true }, null],
      server_switch: { env: "OPENAI4S_STAGE10_SCIENTIFIC_CONNECTORS", extra_sources: true },
    });
    expect(state.rows.map((row) => row.id)).toEqual(["pubmed"]);
    expect(state.env).toBe("OPENAI4S_STAGE10_SCIENTIFIC_CONNECTORS");
    expect(scienceSourcesState({}).rows).toEqual([]);
  });

  it("describes every source the daemon ships in Chinese, and keeps the daemon's English", async () => {
    const sources = ["science.py", "science_more.py", "stage10_science.py"]
      .map((file) => readFileSync(join(REPO, "openai4s", "host", file), "utf8"))
      .join("\n");
    const ids = [...sources.matchAll(/ScienceDatabase\(\s*"([a-z0-9_]+)",/g)].map((m) => m[1]!);
    expect(ids.length).toBeGreaterThan(10);
    // H-58: Crossref, Europe PMC, bioRxiv, medRxiv and GEO are among them.
    expect(ids).toEqual(expect.arrayContaining(["crossref", "europepmc", "biorxiv", "medrxiv", "geo"]));
    await setLang("zh");
    const english = (text: string) => /^[\x20-\x7e]*$/.test(text);
    expect(ids.filter((id) => english(scienceSourceDescription({ id, description: "x" })))).toEqual([]);
    await setLang("en");
    expect(scienceSourceDescription({ id: "pubmed", description: "Biomedical citations." })).toBe(
      "Biomedical citations.",
    );
  });
});

describe("the directory's sync status (G-117)", () => {
  it("says how many entries a sync brought, why one failed, and nothing when none is set", async () => {
    expect(directoryStatusText({ status: "ok", count: 3 })).toEqual({
      text: "Synced 3 entries from the directory.",
      err: false,
    });
    expect(directoryStatusText({ status: "cached", count: 1 })?.err).toBe(false);
    expect(directoryStatusText({ status: "error", error: "EgressBlocked: not allowed" })).toEqual({
      text: "Could not read the directory: EgressBlocked: not allowed",
      err: true,
    });
    expect(directoryStatusText({ status: "off", url: "" })).toBeNull();
    await setLang("zh");
    expect(directoryStatusText({ status: "ok", count: 3 })?.text).toBe("已从目录同步 3 个条目。");
  });
});
