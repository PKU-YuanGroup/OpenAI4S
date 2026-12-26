import { createRequire } from "node:module";
import { describe, expect, it } from "vitest";

import { genomeCoordinates } from "../features/artifacts/genome-coords";
import { fc } from "./fc";

/** Properties of the genome track reader (`scientific_renderers.js`) and the coordinates it shows (`genome-coords.ts`). */

type Feature = { chrom: string; start: number; end: number; label: string };
type Parsed = { format: string; features: Feature[]; invalid: number };
const renderers = createRequire(import.meta.url)("../../../openai4s/server/webui/scientific_renderers.js") as {
  parseGenome: (text: string, filename: string) => Parsed;
};

const chrom = fc.constantFrom("chr1", "chrX", "chr22", "1", "MT", "scaffold_12", "NC_000001.11");
const position = fc.integer({ min: 0, max: 250_000_000 });
const span = fc.integer({ min: 0, max: 100_000 });
/** BED names, including ones that look like DNA or a number. */
const bedName = fc.constantFrom("peak_1", "ACGT", "GATTACA", "N", "1234", "TP53", "exon.2", "rs123", "AC-1", ".");
const score = fc.oneof(fc.integer({ min: 0, max: 1000 }).map(String), fc.constant("."), fc.constant("0.5"));
const strand = fc.constantFrom("+", "-", ".");
const extra = fc.oneof(fc.constantFrom(".", "+", "ACGT", "1e-5", "NA", "gene=TP53;x=1", "-", "inf"), fc.stringMatching(/^[A-Za-z0-9_.;=:-]{1,10}$/));

/** One BED line: the three required fields and `optional` of the nine standard ones, as UCSC orders them. */
const bedLine = fc
  .record({ chrom, start: position, length: span, name: bedName, score, strand, optional: fc.integer({ min: 0, max: 9 }), thick: fc.nat(50) })
  .map((r) => {
    const end = r.start + r.length;
    const standard = [
      r.name,
      r.score,
      r.strand,
      String(r.start + Math.min(r.thick, r.length)),
      String(end),
      "255,0,0",
      "1",
      String(Math.max(1, r.length)) + ",",
      "0,",
    ];
    return { chrom: r.chrom, start: r.start, end, name: r.name, fields: [r.chrom, String(r.start), String(end), ...standard.slice(0, r.optional)] };
  });

const decoration = fc.constantFrom("track name=peaks", "browser position chr1:1-100", "# comment", "");

function bedText(lines: Array<{ fields: string[] }>, extras: string[][], headers: string[], eol: string): string {
  return [...headers, ...lines.map((line, i) => [...line.fields, ...(extras[i] || [])].join("\t"))].join(eol) + eol;
}

describe("reading a BED file", () => {
  /**
   * Rule: a BED file stays BED, every feature at the start and end it
   * writes -- named `.bed`, with any of BED3 to BED12 and any extra columns;
   * unnamed, with the standard columns, or with custom columns after a
   * numeric score and a name that is not a bare number (VCF and GFF need
   * their own evidence).
   * Generalises: a55df1a04, 13c49c8cc
   */
  it("keeps BED as BED, at the coordinates written", async () => {
    await fc.assert(
      fc.property(
        fc.array(bedLine, { minLength: 1, maxLength: 12 }),
        fc.array(fc.array(extra, { maxLength: 4 }), { maxLength: 12 }),
        fc.array(decoration, { maxLength: 3 }),
        fc.constantFrom("named", "unnamed-standard", "unnamed-custom"),
        fc.constantFrom("\n", "\r\n"),
        (lines, extras, headers, kind, eol) => {
          let filename = "peaks.bed";
          let rows: Array<{ chrom: string; start: number; end: number; name: string; fields: string[] }> = lines;
          let custom = extras;
          if (kind !== "named") {
            filename = "regions.txt";
            custom = [];
            if (kind === "unnamed-custom") {
              // BED6+N: the six columns, a numeric score, a name that is not a bare number.
              rows = lines.map((line) => {
                const fields = line.fields.slice(0, 6);
                while (fields.length < 6) fields.push(["peak", "0", "+"][fields.length - 3] as string);
                if (/^\d+$/.test(fields[3] as string)) fields[3] = "peak_" + fields[3];
                if (!/^\d+(?:\.\d+)?$/.test(fields[4] as string)) fields[4] = "0";
                return { ...line, name: fields[3] as string, fields };
              });
              custom = extras;
            }
          }
          const parsed = renderers.parseGenome(bedText(rows, custom, headers, eol), filename);
          expect(parsed.format).toBe("BED");
          expect(parsed.invalid).toBe(0);
          expect(parsed.features.map((f) => [f.chrom, f.start, f.end])).toEqual(rows.map((r) => [r.chrom, r.start, r.end]));
        },
      ),
    );
  });
});

describe("coordinates a genome track shows", () => {
  /**
   * Rule: a feature is shown at the coordinates its file writes: a VCF
   * variant at its POS (a single number, or POS to POS+len(REF)-1), a GFF
   * feature at its start-end, a BED feature at its 0-based start and end.
   * Generalises: 82ee05e9d
   */
  it("shows each format's own coordinates", async () => {
    await fc.assert(
      fc.property(
        chrom,
        fc.integer({ min: 1, max: 250_000_000 }),
        fc.integer({ min: 0, max: 5000 }),
        fc.constantFrom("A", "C", "ACGT", "GATTACA", "N"),
        fc.constantFrom("vcf", "gff", "gtf", "bed"),
        (c, pos, length, ref, format) => {
          let text: string;
          let shown: string;
          if (format === "vcf") {
            text = "##fileformat=VCFv4.2\n" + [c, pos, "rs1", ref, "T", "50", "PASS", "."].join("\t") + "\n";
            shown = ref.length === 1 ? String(pos) : pos + "-" + (pos + ref.length - 1);
          } else if (format === "bed") {
            text = [c, pos, pos + length, "peak"].join("\t") + "\n";
            shown = pos + "-" + (pos + length);
          } else {
            text = [c, "src", "gene", pos, pos + length, ".", "+", ".", "ID=g1"].join("\t") + "\n";
            shown = length === 0 ? String(pos) : pos + "-" + (pos + length);
          }
          const parsed = renderers.parseGenome(text, "track." + format);
          const feature = parsed.features[0] as Feature;
          expect(parsed.features.length).toBe(1);
          expect(genomeCoordinates(parsed.format).interval(feature.start, feature.end)).toBe(shown);
        },
      ),
    );
  });
});
