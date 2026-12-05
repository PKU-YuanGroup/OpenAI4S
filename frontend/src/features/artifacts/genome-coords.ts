import { filesT } from "./copy";
import "./genome-coords.css";

/**
 * H-98: interval coordinates as the file writes them.
 *
 * The parser (`scientific_renderers.js`) normalises every feature to 0-based,
 * half-open `[start, end)`, which is right for drawing and wrong for reading:
 * VCF `POS` and GFF/GTF `start` are 1-based and closed, so a variant at
 * POS 12345 showed as "12,344–12,345" and a GFF feature at 1000–9000 as
 * "999–9,000", while the tooltip added the 1 back. Everything shown to the
 * reader goes through here instead: the file's own coordinates, with the
 * system named once in the header.
 */

/** Formats whose positions are 1-based and closed; BED and bedGraph are 0-based, half-open. */
const ONE_BASED = /^(vcf|gff3?|gtf)$/i;

export type GenomeCoordinates = {
  /** 1 for VCF/GFF/GTF, 0 for BED/bedGraph. */
  base: 0 | 1;
  /** "1-based, closed" / "0-based, half-open", in the UI language. */
  label: string;
  /** `start-end` in the file's coordinates; a 1-based single position is one number. */
  interval: (start: number, end: number) => string;
  /** The same interval with thousands separators, for the track headers. */
  range: (start: number, end: number) => string;
};

export function genomeCoordinates(format: string | null | undefined): GenomeCoordinates {
  const base: 0 | 1 = ONE_BASED.test(String(format || "")) ? 1 : 0;
  const native = (start: number, end: number): [number, number] => (base ? [start + 1, end] : [start, end]);
  const show = (start: number, end: number, sep: string, num: (n: number) => string): string => {
    const [a, b] = native(start, end);
    return base && a === b ? num(a) : num(a) + sep + num(b);
  };
  return {
    base,
    label: filesT(base ? "viewer.genome.coords.oneBased" : "viewer.genome.coords.zeroBased"),
    interval: (start, end) => show(start, end, "-", String),
    range: (start, end) => show(start, end, "–", (n) => n.toLocaleString()),
  };
}
