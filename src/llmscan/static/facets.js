// The filters at the side. Each one counts what the others let through.

import { $, amount, fill, h, icon, keep, nameOf, plainButton } from "./dom.js";
import { EVERY_TYPE, FATES, HERE, VIEWS, fateOf, filter, folderOf, label, passes, scan, setFilter, setSure, showsType, typeOf } from "./state.js";

const FEW = 8;
export const LEVELS = { high: "High", medium: "Medium", low: "Low, names only" };
const NAMES_ONLY = "The name of a tool or model appears. That alone proves nothing.";

/** What a click does, here and in the charts. A second one shows everything again. */
export const pick = {
  tools: (tool) => setFilter({ tool: filter.tool === tool ? null : tool, picked: false }),
  folders: (folder) => setFilter({ ...(folder === HERE ? { here: !filter.here } : { folder, here: false }), picked: false }),
  types(type, { ctrlKey, metaKey, shiftKey } = {}) { // as in a list of files, Ctrl adds another one
    if (isOnly(type)) setTypes(EVERY_TYPE);
    else if (filter.types !== EVERY_TYPE && (ctrlKey || metaKey || shiftKey)) tickType(type, !showsType(type));
    else setTypes({ only: true, named: new Set([type]) });
  },
  sure: (level) => setSure(level, !filter.sure.has(level)),
};
export const oneUp = () => pick.folders(filter.folder.replace(/[^/]*\/$/, ""));

/* Kinds of files */

const setTypes = (types) => setFilter({ types, picked: false });
const isOnly = (type) => filter.types.only && filter.types.named.size === 1 && filter.types.named.has(type);

/** Show a kind of file or leave it out. With the last one that was left out, there is no filter any more. */
function tickType(type, on) {
  const { only } = filter.types, named = new Set(filter.types.named);
  if (on === only) named.add(type);
  else named.delete(type);
  const every = only ? scan.findings.every((f, index) => scan.hidden.has(index) || !filter.sure.has(f.confidence) || named.has(typeOf(f.path))) : !named.size;
  setTypes(every ? EVERY_TYPE : { only, named });
}

/** What is chosen of the kinds in a few words, and what takes each of them back. */
export function typeChips() {
  const { only, named } = filter.types, back = () => setTypes(EVERY_TYPE);
  if (filter.types === EVERY_TYPE) return [];
  if (named.size > 3 || !named.size) return [[only ? (named.size ? `${named.size} file types` : "No file type") : `All but ${named.size} file types`, back]];
  if (!only) return [[`All but ${[...named].map((type) => (type[0] === "." ? type : `\u201c${type}\u201d`)).join(", ")}`, back]];
  return [...named].map((type) => [type, () => (isOnly(type) ? back() : tickType(type, false))]);
}

export const thisFolder = () => `Directly in ${filter.folder || `${nameOf(scan.root)}/`}`;
/** What the line of a folder says. Results that are in none of the folders have a line of their own, so that nothing is missing. */
export const folderLine = (folder) => (folder === HERE ? { text: "Directly here", title: thisFolder(), on: filter.here } : { text: folder.slice(filter.folder.length), title: folder, on: false });

/* The numbers */

export const none = () => ({ all: 0, ...Object.fromEntries(Object.keys(FATES).map((fate) => [fate, 0])) });
/** How many results there are of each kind, together and by what cleaning does with them. */
export let counted;

function count() {
  counted = { all: none(), tools: new Map(), folders: new Map(), types: new Map(), sure: new Map(Object.keys(LEVELS).map((level) => [level, none()])) };
  const { all, tools, folders, types, sure } = counted;
  const add = (map, key, fate, ticked = true) => {
    if (!map.has(key)) map.set(key, none());
    if (!ticked) return; // it stays in the list with a zero, or everything below would move while kinds of files are ticked
    const sums = map.get(key);
    sums.all++;
    sums[fate]++;
  };
  scan.findings.forEach((finding, index) => {
    if (scan.hidden.has(index)) return;
    const ok = passes(finding);
    if (!ok.text || !ok.phrase || !ok.folder) return;
    const fate = fateOf(finding);
    if (ok.sure && ok.tool) add(folders, folderOf(finding.path), fate, ok.type);
    if (!ok.here) return;
    if (ok.sure) add(tools, finding.llm, fate, ok.type);
    if (ok.sure && ok.tool) add(types, typeOf(finding.path), fate);
    if (ok.sure && ok.tool && ok.type) {
      all.all++;
      all[fate]++;
    }
    if (ok.tool && ok.type) add(sure, finding.confidence, fate);
  });
}

const open = new Set(); // the lists that are shown to their end
const openers = new Map(), orders = new Map();

/** The biggest ones first, only a few of them until someone asks for all, and the button for that. As long as a scan finds more, nothing moves away from under the mouse. */
export function ranking(kind, node, few = FEW, zeros = true) {
  const list = `${kind} ${zeros}`, before = scan.running && node.matches(":hover") ? orders.get(list) : null, place = (key) => before?.get(key) ?? Infinity;
  const sorted = [...counted[kind]].filter(([, sums]) => zeros || sums.all).sort(([a, x], [b, y]) => (before && place(a) !== place(b) ? place(a) - place(b) : y.all - x.all || a.localeCompare(b)));
  orders.set(list, new Map(sorted.map(([key], i) => [key, i])));
  if (sorted.length <= few + 1) return { rows: sorted, rest: [], more: null };
  if (!openers.has(list)) openers.set(list, plainButton("", () => { if (!open.delete(list)) open.add(list); setFilter({}); }));
  const shown = open.has(list) ? sorted.length : few, more = openers.get(list);
  more.textContent = open.has(list) ? "Show fewer" : `Show all ${sorted.length}`;
  return { rows: sorted.slice(0, shown), rest: sorted.slice(shown), more };
}

/* The lists */

const isMono = (kind, key) => (kind === "folders" && key !== HERE) || (kind === "types" && key[0] === ".");
const newButton = (kind) => (key) => h("button", { type: "button", className: "facet", "data-key": key, onclick: (event) => pick[kind](key, event) },
  h("i"), h("span", { className: isMono(kind, key) ? "mono" : "" }), h("b"));

/** How long the bar behind a line is. */
function show(bar, { all }, rows) {
  bar.hidden = !all;
  bar.style.width = `${(all / Math.max(...rows.map(([, sums]) => sums.all))) * 100}%`;
}

/** A list in which a click picks one. */
function buttons(kind, node, look) {
  const { rows, more } = ranking(kind, node), nodes = keep(`side ${kind}`, rows.map(([key]) => key), newButton(kind));
  rows.forEach(([key, sums], i) => {
    const [bar, name, number] = nodes[i].children, { text, title = text, on } = look(key);
    show(bar, sums, rows);
    name.textContent = text;
    number.textContent = amount(sums.all);
    Object.assign(nodes[i], { title, ariaPressed: String(on) });
  });
  return [...nodes, more].filter(Boolean);
}

function newTick(type) {
  const box = h("input", { type: "checkbox", "data-key": type, onchange: () => tickType(type, box.checked) });
  return h("div", { className: "facet" }, h("i"), h("label", { title: type }, box, h("span", { className: isMono("types", type) ? "mono" : "" }, type)),
    h("div", {}, h("button", { type: "button", "data-key": `only ${type}`, onclick: () => pick.types(type) }), h("b")));
}

const everyType = h("input", { type: "checkbox", "data-key": "every", onchange: () => setTypes(everyType.checked ? EVERY_TYPE : { only: true, named: new Set() }) });
const everyRow = h("label", { className: "facet" }, everyType, h("span", {}, "All"), h("b"));

/** The kinds of files. What is ticked is shown. */
function ticks() {
  const { rows, more } = ranking("types", $("by-type")), nodes = keep("side types", rows.map(([type]) => type), newTick);
  rows.forEach(([type, sums], i) => {
    const [bar, { firstChild: box }, { firstChild: only, lastChild: number }] = nodes[i].children, words = isOnly(type) ? "All" : "Only";
    show(bar, sums, rows);
    box.checked = showsType(type);
    Object.assign(only, { textContent: words, ariaLabel: words === "All" ? "All file types" : `Only ${type}`, hidden: counted.types.size < 2 });
    number.textContent = amount(sums.all);
  });
  const all = [...counted.types], shown = all.filter(([type]) => showsType(type)).length;
  everyType.checked = shown === all.length;
  everyType.indeterminate = shown > 0 && shown < all.length;
  everyRow.lastChild.textContent = amount(all.reduce((sum, [, sums]) => sum + sums.all, 0));
  return [all.length > 2 ? everyRow : null, ...nodes, more].filter(Boolean);
}

const newView = (name) => h("button", { type: "button", className: "facet", "data-key": name, onclick: () => setFilter({ view: name, picked: true }) }, icon(VIEWS[name].icon), h("span", {}, VIEWS[name].title), h("b"));
const newLevel = (level) => h("label", { className: "facet", title: level === "low" ? NAMES_ONLY : null },
  h("input", { type: "checkbox", value: level, "data-key": level, onchange: () => pick.sure(level) }), h("span", {}, LEVELS[level]), h("b"));
const up = h("button", { type: "button", className: "facet", "data-key": "up", title: "One folder up", onclick: oneUp }, icon("left"), h("span", { className: "mono" }));

/** The lists get longer and shorter. What the mouse is on, or else the keyboard, stays where it is on the screen. Returns what to call when they have changed. */
export function holdStill() {
  const line = $("facets").querySelector(".facet:hover") ?? $("facets").querySelector(".facet:focus-within"), top = line?.getBoundingClientRect().top;
  return () => { if (line?.isConnected) (line.closest(".side") ?? document.scrollingElement).scrollTop += line.getBoundingClientRect().top - top; };
}

export function renderFacets(views) {
  count();

  const names = Object.keys(VIEWS), entries = keep("views", names, newView);
  names.forEach((name, i) => {
    entries[i].setAttribute("aria-current", String(name === filter.view));
    entries[i].lastChild.textContent = amount(views[name]);
  });
  fill($("views"), entries);

  $("tools-facet").hidden = !counted.tools.size;
  fill($("by-tool"), buttons("tools", $("by-tool"), (tool) => ({ text: label(tool), on: filter.tool === tool })));

  $("folders-facet").hidden = !counted.folders.size && !filter.folder;
  up.lastChild.textContent = filter.folder;
  fill($("by-folder"), [...(filter.folder ? [up] : []), ...buttons("folders", $("by-folder"), folderLine)]);

  $("types-facet").hidden = !counted.types.size && filter.types === EVERY_TYPE;
  fill($("by-type"), ticks());

  const levels = Object.keys(LEVELS), ticked = keep("levels", levels, newLevel);
  levels.forEach((level, i) => {
    ticked[i].firstChild.checked = filter.sure.has(level);
    ticked[i].lastChild.textContent = amount(counted.sure.get(level).all);
  });
  fill($("sure"), ticked);
}
