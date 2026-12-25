import { describe, expect, it } from "vitest";

import { bindModalDismiss } from "../features/chrome/modal";
import { backdropClicked, notePress } from "../features/customize/dismiss";
import { fc } from "./fc";

/**
 * Properties of closing a dialog from its backdrop (the scrim): chrome's
 * `bindModalDismiss` and Customize's `notePress` / `backdropClicked`.
 *
 * A gesture is a press and a release. The browser fires the click on the
 * common ancestor of the two, so a press in a field released over the scrim
 * clicks the scrim; a release outside the window fires no click; a key that
 * activates a control clicks it with no press at all.
 */
type Where = "scrim" | "field";
type Gesture =
  { kind: "drag"; down: Where; up: Where | "outside" } | { kind: "key" };

const gesture: fc.Arbitrary<Gesture> = fc.oneof(
  fc.record({
    kind: fc.constant("drag" as const),
    down: fc.constantFrom<Where>("scrim", "field"),
    up: fc.constantFrom<Where | "outside">("scrim", "field", "outside"),
  }),
  fc.constant({ kind: "key" as const }),
);

/** Where the gesture's click lands, or null when it fires none. */
function clickTarget(g: Gesture): Where | null {
  if (g.kind === "key") return "field";
  if (g.up === "outside") return null;
  return g.down === "scrim" || g.up === "scrim" ? "scrim" : "field";
}

/** The rule: a gesture closes the dialog only if it pressed and clicked on the scrim. */
const shouldClose = (g: Gesture): boolean =>
  g.kind === "drag" && g.down === "scrim" && clickTarget(g) === "scrim";

type Listener = (e: { target: object }) => void;
function fakeScrim() {
  const listeners = new Map<string, Listener[]>();
  return {
    listeners,
    addEventListener(type: string, fn: Listener) {
      listeners.set(type, [...(listeners.get(type) ?? []), fn]);
    },
    fire(type: string, target: object) {
      for (const fn of listeners.get(type) ?? []) fn({ target });
    },
  };
}

describe("closing a dialog from its backdrop", () => {
  /**
   * Rule: over any sequence of gestures, chrome's modal closes exactly once
   * for each gesture that both pressed and clicked on the scrim -- a text
   * selection dragged out of a field onto the scrim never closes it.
   * Generalises: b8545b564
   */
  it("chrome's modal closes only for a press and click on the scrim", async () => {
    await fc.assert(
      fc.property(fc.array(gesture, { maxLength: 12 }), (gestures) => {
        const scrim = fakeScrim();
        const field = {};
        const at = (w: Where) => (w === "scrim" ? scrim : field);
        let closes = 0;
        bindModalDismiss(scrim as unknown as HTMLElement, null, () => {
          closes += 1;
        });
        let expected = 0;
        for (const g of gestures) {
          if (g.kind === "drag") scrim.fire("pointerdown", at(g.down));
          const target = clickTarget(g);
          if (target) scrim.fire("click", at(target));
          if (shouldClose(g)) expected += 1;
          expect(closes).toBe(expected);
        }
      }),
    );
  });

  /**
   * Rule: the same for Customize and its nested editor's backdrop, which
   * remember the press per backdrop through `notePress`.
   * Generalises: fb54f53f8
   */
  it("Customize's backdrop closes only for a press and click on the backdrop", async () => {
    await fc.assert(
      fc.property(fc.array(gesture, { maxLength: 12 }), (gestures) => {
        const backdrop = {} as EventTarget;
        const field = {} as EventTarget;
        const at = (w: Where) => (w === "scrim" ? backdrop : field);
        for (const g of gestures) {
          if (g.kind === "drag")
            notePress({ target: at(g.down), currentTarget: backdrop });
          const target = clickTarget(g);
          if (!target) continue;
          const closed = backdropClicked({
            target: at(target),
            currentTarget: backdrop,
          });
          expect(closed).toBe(shouldClose(g));
        }
      }),
    );
  });
});
