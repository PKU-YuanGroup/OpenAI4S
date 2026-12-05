import { describe, expect, it } from "vitest";
import { errorHeadline, outputDigest } from "./cellDigest";

/**
 * R1-UIA-3: a cell row's digest (H-30) is the line a terminal would show. It
 * printed colour codes as text ("[31mred [0m and [1;32mbold green [0m" for a
 * cell that printed coloured words), and a progress line redrawn with "\r"
 * read as its first state ("0%| | 0/3 33%|...") when the cell had reached 100%.
 */
describe("the cell digest reads like the terminal (R1-UIA-3)", () => {
  it("drops colour and cursor codes", () => {
    expect(outputDigest("ok", { stdout: "\x1b[31mred\x1b[0m and \x1b[1;32mbold green\x1b[0m\n" })).toBe(
      "red and bold green",
    );
    expect(errorHeadline("Traceback\n\x1b[1;31mValueError\x1b[0m: bad input\n")).toBe("ValueError: bad input");
    expect(outputDigest("failed", { error: "\x1b[31mError in f() : boom\x1b[39m" })).toBe("Error in f() : boom");
  });

  it("shows a redrawn line's last state", () => {
    const bar = "  0%|          | 0/3\r 33%|###       | 1/3\r100%|##########| 3/3";
    expect(outputDigest("ok", { stdout: bar + "\n" })).toBe("100%|##########| 3/3");
    expect(outputDigest("ok", { stdout: "fitting\nstep 1/2\rstep 2/2\r" })).toBe("step 2/2");
    expect(outputDigest("ok", { stdout: "done\r\n" })).toBe("done");
  });
});
