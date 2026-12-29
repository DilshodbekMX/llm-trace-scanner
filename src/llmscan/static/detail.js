// One result in its file, and what cleaning would do to it.

import { $, amount, copyButton, h, icon, iconButton, marked, nameOf, pathParts, plural, sentence } from "./dom.js";
import { ask } from "./api.js";
import { cleanable, scan, setFilter, viewOf } from "./state.js";

/** What a result is, in a few words. */
export const about = (f) => [f.description, f.path.endsWith("/") ? plural(f.count, "file") : f.count > 1 ? `${amount(f.count)} times` : "",
  f.confidence === "high" ? "" : `${f.confidence} confidence`].filter(Boolean).join(", ");

export const codeLines = (lines) => lines.map(({ kind, line, text, part }) =>
  h("div", { "data-line": line ?? "", className: { "-": "del", "+": "add", "@": "gap" }[kind] ?? "" }, h("span", {}, kind === "+" ? text : marked(text, part))));

function effect(f, { refused, lines = [] }) {
  if (refused) return ["see", `Cleaning would leave this file alone: ${refused}.`];
  if (f.action === "report") return ["see", "Cleaning does not touch this, because your program or your text may need it."];
  if (f.action === "move") return ["backup", f.path.endsWith("/") ? "The whole folder goes to the backup." : "The file goes to the backup."];
  if (f.action === "suggest") return ["cut", "Only the marked words are cut out, if you tick it."];
  if (lines.some(({ kind }) => kind === "+")) return ["erase", "The marked text is removed, the rest stays."];
  const gone = lines.filter(({ kind }) => kind === "-").length;
  return ["erase", gone > 1 ? `These ${gone} lines are removed.` : "The whole line is removed."];
}

function content({ files, more, lines }) {
  if (files) return h("div", { className: "code" }, files.map((file) => h("div", {}, h("span", {}, file))), more ? h("div", {}, h("span", {}, "and more")) : null);
  if (!lines.some((line) => line.text.trim())) return h("p", { className: "note" }, "The file is empty.");
  return h("div", { className: "code" }, codeLines(lines));
}

let latest = 0;

export async function showDetail(node, index, { tick, hide, step, close }) {
  const mine = ++latest;
  const f = scan.findings[index];
  let context, body;
  try {
    context = await ask("context", { scan: scan.id, index });
    body = content(context);
  } catch (error) {
    body = h("p", { className: "note" }, error.message);
  }
  if (step && mine !== latest) return; // another result was chosen in the meantime
  const [sign, text] = context ? effect(f, context) : [];
  node.replaceChildren(
    h("header", { className: "detailhead" },
      h("h2", { className: "path" }, pathParts(f.path), f.line ? h("i", {}, `:${f.line}`) : null),
      copyButton("Copy the path", () => `${scan.root}/${f.path}${f.line ? `:${f.line}` : ""}`),
      step && [iconButton("up", "Previous result", () => step(-1)), iconButton("down", "Next result", () => step(1)), iconButton("close", "Back to the summary", close)]),
    h("p", { className: "kind" }, about(f)),
    body,
    ...(text ? [h("p", { className: "effect" }, icon(sign), text)] : []),
    h("div", { className: "decide" },
      cleanable(index) ? h("label", {}, h("input", { type: "checkbox", "data-tick": index, checked: !scan.kept.has(index), onchange: (event) => tick([index], event.target.checked) }), "Clean this") : null,
      h("button", { type: "button", title: "Adds this file and rule to .llmscanignore", onclick: () => hide(index) }, "Not a trace, hide it")),
    h("p", { className: "facts" }, h("span", {}, "Rule ", h("code", {}, f.id)), h("span", {}, sentence(`${f.confidence} confidence`).slice(0, -1)), h("span", {}, `Severity ${f.severity}`)));
}

const FATES = {
  move: ["file goes to the backup", "files and folders go to the backup"], strip: ["text is removed", "texts are removed"],
  suggest: ["inside a sentence, for you to decide", "inside sentences, for you to decide"], report: ["only reported", "only reported"],
};

/** All results in a few numbers, for as long as none of them is open. */
export function showSummary() {
  latest++;
  const sums = { move: 0, strip: 0, suggest: 0, report: 0 };
  scan.findings.forEach((f, index) => { if (f.confidence !== "low" && !scan.hidden.has(index)) sums[f.action]++; });
  const found = Object.entries(sums).filter(([, count]) => count);
  const clean = sums.move + sums.strip;
  $("detail").replaceChildren(h("div", { className: "overall" },
    h("h2", {}, nameOf(scan.root)),
    h("p", { className: "big" }, h("b", {}, amount(clean)), clean === 1 ? "trace to clean" : "traces to clean"),
    h("div", { className: "stack", ariaHidden: "true" }, found.map(([action, count]) => {
      const share = h("i", { "data-action": action });
      share.style.flex = `${count} 1 0`;
      return share;
    })),
    h("ul", { className: "key" }, found.map(([action, count]) => h("li", {}, h("button", {
      type: "button", "data-action": action, onclick: () => setFilter({ view: viewOf({ action }), picked: true }),
    }, h("i"), h("b", {}, amount(count)), FATES[action][count === 1 ? 0 : 1])))),
    scan.running ? null : [h("p", { className: "note" }, scan.summary), h("p", { className: "note" }, "Pick a result to see it in its file. ", h("kbd", {}, "↑"), " ", h("kbd", {}, "↓"), " go through them.")]));
}
