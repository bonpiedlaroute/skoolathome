// Text with formulas: what is between two $ signs is typeset by KaTeX.

import katex from "katex";

const escapeHtml = (text: string) =>
  text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

const BOLD = /\*\*([^*\n]+?)\*\*/g;

/** Safe HTML for a prompt: plain text is escaped, formulas are rendered. */
export function renderText(text: string): string {
  return text
    .split("$")
    .map((part, index) => {
      // The model writes **words** in bold now and then: shown in bold, never as stars.
      if (index % 2 === 0) return escapeHtml(part).replace(BOLD, "<strong>$1</strong>").replace(/\n/g, "<br>");
      try {
        return katex.renderToString(part, { throwOnError: false, output: "html" });
      } catch {
        return escapeHtml(part);
      }
    })
    .join("");
}
