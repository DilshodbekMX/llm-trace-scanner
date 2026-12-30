// One result in its file, and what cleaning would do to it.

import { $, amount, complain, copyButton, fill, h, icon, iconButton, keep, marked, nameOf, pathParts, plainButton, plural, sentence } from "./dom.js";
import { ask, load } from "./api.js";
import { counted } from "./facets.js";
import { FATES, cleanable, filtering, scan, setFilter, viewOf, wide } from "./state.js";

const becomes = (f) => f.replacement && `becomes \u201c${f.replacement}\u201d`;

/** What a result is, in a few words. */
export const about = (f) => [f.description, becomes(f), f.path.endsWith("/") ? plural(f.count, "file") : f.count > 1 ? `${amount(f.count)} times` : "",
  f.confidence === "high" ? "" : `${f.confidence} confidence`].filter(Boolean).join(", ");

/** The same for the list, where the phrase itself is marked already. */
export const brief = (f) => (f.replacement ? sentence(becomes(f)).slice(0, -1) : about(f));

export const codeLines = (lines) => lines.map(({ kind, line, text, part, also = [] }) =>
  h("div", { "data-line": line ?? "", className: { "-": "del", "+": "add", "@": "gap" }[kind] ?? "" }, h("span", {}, part && part[1] > part[0] ? marked(text, [part, ...also]) : text)));

function effect(f, { refused, lines = [] }) {
  if (refused) return ["see", `Cleaning would leave this file alone: ${refused}.`];
  if (f.yours) return ["see", `Cleaning leaves this alone, because \u201c${f.yours}\u201d is what you put in the place of a phrase of yours.`];
  if (f.category === "filename") return ["see", "The name of the file gives it away. The scanner does not rename files."];
  if (f.stays) return ["see", `This stays, because ${/\.(diff|patch)$/i.test(f.path) ? "a patch may not apply any more after a change" : "a program works with that name"}. You can change it in the editor.`];
  if (f.action === "report" && f.category === "file") return ["see", "This stays unless you tick it, because other programs use that name as well. Then it goes to the backup."];
  if (f.action === "report") return ["see", "This stays unless you tick it, because your program or your text may need it. In the review you remove the words or put others in their place."];
  if (f.action === "move") return ["backup", f.path.endsWith("/") ? "The whole folder goes to the backup." : "The file goes to the backup."];
  if (f.action === "suggest") return ["cut", "Only the marked words are cut out, if you tick it."];
  if (f.replacement) return ["swap", `The marked text is replaced with \u201c${f.replacement}\u201d.`];
  if (lines.some(({ kind }) => kind === "+")) return ["erase", "The marked text is removed, the rest stays."];
  const gone = lines.filter(({ kind }) => kind === "-").length;
  return ["erase", gone > 1 ? `These ${gone} lines are removed.` : "The whole line is removed."];
}

/** What it takes to change a file that is read-only. */
const unlocking = ({ own, owner }, f) => `The file is read-only${own ? "" : ` and belongs to ${owner}`}. ${f.stays ? "You can still edit it" : "You can still clean or edit it"}${
  own ? ", but are asked first." : ", and the system asks for your password then."}`;

function content({ files, more, lines, binary, only_name: onlyName }) {
  const note = (text) => h("p", { className: "note" }, text);
  if (files) return h("div", { className: "code" }, files.map((file) => h("div", {}, h("span", {}, file))), more ? h("div", {}, h("span", {}, "and more")) : null);
  if (binary) return note("This is not a text file.");
  if (!lines.some((line) => line.text.trim())) return note("The file is empty.");
  return [onlyName ? note("Only the file name mentions it, not the text.") : null,
    h("div", { className: "code" }, codeLines(lines), more ? h("div", { className: "note" }, h("span", {}, `and ${plural(more, "more place")}`)) : null)];
}

let latest = 0;

export async function showDetail(node, index, { tick, hide, edit, step, close }) {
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
      h("h2", { className: "path" }, pathParts(f.path, context?.name), f.line ? h("i", {}, `:${f.line}`) : null),
      copyButton("Copy the path", () => `${scan.root}/${f.path}${f.line ? `:${f.line}` : ""}`),
      step && [iconButton("up", "Previous result", () => step(-1)), iconButton("down", "Next result", () => step(1)), iconButton("close", "Back to the summary", close)]),
    h("p", { className: "kind" }, about(f)),
    ...[body].flat().filter(Boolean),
    ...(text ? [h("p", { className: "effect" }, icon(sign), text)] : []),
    ...(context?.lock && !context.unfit ? [h("p", { className: "effect" }, icon("lock"), unlocking(context.lock, f))] : []),
    h("div", { className: "decide" },
      cleanable(index) ? h("label", {}, h("input", { type: "checkbox", "data-tick": index, checked: !scan.kept.has(index), onchange: (event) => tick([index], event.target.checked) }), "Clean this") : null,
      context?.unfit && h("span", { className: "note" }, `It cannot be edited here, because ${context.unfit}.`),
      context?.unfit === null && h("button", { type: "button", title: "Edit the file here (E)", onclick: () => edit(index) }, icon("edit"), "Edit"),
      h("button", { type: "button", title: "Adds this file and rule to .llmscanignore", onclick: () => hide(index) }, "Not a trace, hide it")),
    h("p", { className: "facts" }, h("span", {}, "Rule ", h("code", {}, f.id)), h("span", {}, sentence(`${f.confidence} confidence`).slice(0, -1)), h("span", {}, `Severity ${f.severity}`)));
  if (step) node.scrollTop = 0; // the last result may have been read to its end
}

/** What the scan was like. */
export const summary = () => [scan.summary, scan.outdated && " Your own phrases or patterns have changed since then. ", scan.outdated && plainButton("Look for the new ones", () => {
  location.hash = "phrases";
  load("./phrases.js").then(({ lookNow }) => lookNow()).catch(complain);
})].filter(Boolean);

const newFate = (fate) => h("li", {}, h("button", { type: "button", "data-action": fate, "data-key": fate, onclick: () => setFilter({ view: viewOf({ action: fate === "replace" ? "strip" : fate }), picked: true }) },
  h("i"), h("b"), h("span")));
const overall = h("div", { className: "overall" }), beside = h("div", { className: "chartbox" }), fates = h("ul", { className: "key" });

/** What the lists at the side let through, in a few numbers and charts, for as long as no result is open. */
export function showSummary() {
  latest++;
  const { move, strip, replace } = counted.all, clean = move + strip + replace;
  const found = Object.keys(FATES).map((fate) => [fate, counted.all[fate]]).filter(([, count]) => count);
  if (!overall.isConnected) $("detail").replaceChildren(overall, beside);
  const items = keep("fates", found.map(([fate]) => fate), newFate);
  found.forEach(([fate, count], i) => {
    const [, number, words] = items[i].firstChild.children;
    number.textContent = amount(count);
    words.textContent = FATES[fate][count === 1 ? 0 : 1];
  });
  fill(fates, items);
  fill(overall, [
    h("h2", {}, nameOf(scan.root)),
    scan.running ? null : h("p", { className: "note" }, summary()),
    h("p", { className: "big" }, h("b", {}, amount(clean)), `${clean === 1 ? "trace" : "traces"} to clean${filtering() ? " with your filters" : ""}`),
    h("div", { className: "stack", ariaHidden: "true" }, found.map(([action, count]) => {
      const share = h("i", { "data-action": action });
      share.style.flex = `${count} 1 0`;
      return share;
    })),
    fates,
    h("p", { className: "note" }, "Pick a result to see it in its file. ", h("kbd", {}, "↑"), " ", h("kbd", {}, "↓"), " go through them."),
  ].filter(Boolean));
  draw();
}

let charts = null;
/** The charts are below the numbers, or above the list when there is no room beside it. */
async function draw() {
  if (!wide.matches && !$("charts").open) return;
  charts ??= await load("./charts.js").catch(() => ({ showCharts: (where) => where.replaceChildren(noCharts) }));
  charts.showCharts(wide.matches ? beside : $("charts-here"));
}
const noCharts = h("p", { className: "note" }, "The charts could not be loaded. Start the scanner again in the terminal, then reload this page.");
$("charts").addEventListener("toggle", draw);
