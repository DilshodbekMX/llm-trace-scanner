// The filters at the side. Each one counts what the others let through.

import { $, amount, fill, h, icon, plainButton } from "./dom.js";
import { FATES, VIEWS, fateOf, filter, label, passes, scan, setFilter, setSure, typeOf } from "./state.js";

const FEW = 8;
export const LEVELS = { high: "High", medium: "Medium", low: "Low, names only" };
const NAMES_ONLY = "The name of a tool or model appears. That alone proves nothing.";

/** What a click does, here and in the charts. A second one shows everything again. */
export const pick = {
  tools: (tool) => setFilter({ tool: filter.tool === tool ? null : tool, picked: false }),
  folders: (folder) => setFilter({ folder, picked: false }),
  types(type, { ctrlKey, metaKey, shiftKey }) { // as in a list of files, Ctrl adds another one
    const before = filter.types, more = ctrlKey || metaKey || shiftKey;
    const types = new Set(more ? before : []);
    if (more && before.has(type)) types.delete(type);
    else if (more || before.size !== 1 || !before.has(type)) types.add(type);
    setFilter({ types, picked: false });
  },
  sure: (level) => setSure(level, !filter.sure.has(level)),
};
export const oneUp = () => pick.folders(filter.folder.replace(/[^/]*\/$/, ""));

/** The folder right below the chosen one that a finding is in. */
function folderOf(path) {
  const at = path.indexOf("/", filter.folder.length);
  return at >= 0 && at < path.length - 1 ? path.slice(0, at + 1) : null;
}

/* The numbers */

export const none = () => ({ all: 0, ...Object.fromEntries(Object.keys(FATES).map((fate) => [fate, 0])) });
/** How many results there are of each kind, together and by what cleaning does with them. */
export let counted;

function count() {
  counted = { all: none(), tools: new Map(), folders: new Map(), types: new Map(), sure: new Map(Object.keys(LEVELS).map((level) => [level, none()])) };
  const { all, tools, folders, types, sure } = counted;
  const add = (map, key, fate) => {
    if (!key) return;
    if (!map.has(key)) map.set(key, none());
    const sums = map.get(key);
    sums.all++;
    sums[fate]++;
  };
  scan.findings.forEach((finding, index) => {
    if (scan.hidden.has(index)) return;
    const ok = passes(finding);
    if (!ok.text || !ok.phrase || !ok.folder) return;
    const fate = fateOf(finding);
    if (ok.sure && ok.type) add(tools, finding.llm, fate);
    if (ok.sure && ok.tool && ok.type) {
      add(folders, folderOf(finding.path), fate);
      all.all++;
      all[fate]++;
    }
    if (ok.sure && ok.tool) add(types, typeOf(finding.path), fate);
    if (ok.tool && ok.type) add(sure, finding.confidence, fate);
  });
}

const open = new Set(); // the lists that are shown to their end

/** The biggest ones first, only a few of them until someone asks for all, and the button for that. */
export function ranking(kind, list = kind, few = FEW) {
  const sorted = [...counted[kind]].sort(([a, x], [b, y]) => y.all - x.all || a.localeCompare(b));
  if (sorted.length <= few + 1) return { rows: sorted, rest: [], more: null };
  const shown = open.has(list) ? sorted.length : few;
  return {
    rows: sorted.slice(0, shown), rest: sorted.slice(shown),
    more: plainButton(open.has(list) ? "Show fewer" : `Show all ${sorted.length}`, () => { if (!open.delete(list)) open.add(list); setFilter({}); }),
  };
}

/* The lists */

function facet({ key, text, sums, most, on, run, mono = false, title = text }) {
  const bar = h("i");
  bar.style.width = `${(sums.all / most) * 100}%`;
  return h("button", { type: "button", className: "facet", "data-key": key, title, ariaPressed: String(on), onclick: run },
    bar, h("span", { className: mono ? "mono" : "" }, text), h("b", {}, amount(sums.all)));
}

function list(kind, look) {
  const { rows, more } = ranking(kind);
  return [...rows.map(([key, sums]) => facet({ key, sums, most: rows[0][1].all, run: (event) => pick[kind](key, event), ...look(key) })), more].filter(Boolean);
}

export function renderFacets(views) {
  count();

  fill($("views"), Object.entries(VIEWS).map(([name, view]) => h("button", {
    type: "button", className: "facet", "data-key": name, "aria-current": String(name === filter.view), onclick: () => setFilter({ view: name, picked: true }),
  }, icon(view.icon), h("span", {}, view.title), h("b", {}, amount(views[name])))));

  $("tools-facet").hidden = !counted.tools.size;
  fill($("by-tool"), list("tools", (tool) => ({ text: label(tool), on: filter.tool === tool })));

  $("folders-facet").hidden = !counted.folders.size && !filter.folder;
  const up = filter.folder && h("button", { type: "button", className: "facet", "data-key": "up", title: "One folder up", onclick: oneUp }, icon("left"), h("span", { className: "mono" }, filter.folder));
  fill($("by-folder"), [up, ...list("folders", (folder) => ({ text: folder.slice(filter.folder.length), title: folder, on: false, mono: true }))].filter(Boolean));

  $("types-facet").hidden = !counted.types.size && !filter.types.size;
  fill($("by-type"), list("types", (type) => ({ text: type, title: `${type}. Hold Ctrl to pick more than one`, on: filter.types.has(type), mono: type[0] === "." })));

  fill($("sure"), Object.entries(LEVELS).map(([level, text]) => h("label", { className: "facet", title: level === "low" ? NAMES_ONLY : null },
    h("input", { type: "checkbox", value: level, "data-key": level, checked: filter.sure.has(level), onchange: () => pick.sure(level) }),
    h("span", {}, text), h("b", {}, amount(counted.sure.get(level).all)))));
}
