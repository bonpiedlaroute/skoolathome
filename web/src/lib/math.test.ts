import { describe, expect, it } from "vitest";

import { renderText } from "./math";

describe("renderText", () => {
  it("shows the model's **words** in bold, escaped, never as stars", () => {
    expect(renderText("Explique pourquoi un **triangle équilatéral** a 3 axes.")).toBe(
      "Explique pourquoi un <strong>triangle équilatéral</strong> a 3 axes.",
    );
    expect(renderText("**<b>x</b>**")).toBe("<strong>&lt;b&gt;x&lt;/b&gt;</strong>");
  });

  it("leaves a fill-in blank alone", () => {
    expect(renderText("Le côté ___ mesure 3 cm.")).toBe("Le côté ___ mesure 3 cm.");
  });
});
