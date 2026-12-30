// The results as pictures: which tools, where, in which kinds of files, and how sure that is. A click does what it does in the lists at the side.

import { amount, fill, h, iconButton } from "./dom.js";
import { LEVELS, counted, none, oneUp, pick, ranking } from "./facets.js";
import { FATES, filter, label, scan } from "./state.js";

const SLICES = 5; // more colours than that are hard to tell apart
const OTHERS = "others";
const GAP = 0.03, SLIVER = 0.03; // between two slices, and how much of the smallest one is still to be seen

const says = new WeakMap(); // what a bar or a slice tells when the mouse is on it

const percent = (part, whole) => {
  const exact = (part / whole) * 100;
  return part && exact < 0.5 ? "<1%" : part < whole && exact >= 99.5 ? ">99%" : `${Math.round(exact)}%`;
};

/* The same nodes stay for as long as there is something to show in them, so that bars grow while a scan runs */

const kept = new Map();
function keep(id, keys, make) {
  const before = kept.get(id) ?? new Map();
  const now = new Map(keys.map((key) => [key, before.get(key) ?? make(key)]));
  kept.set(id, now);
  return [...now.values()];
}

/* Bars */

function newBar(kind, key, text, mono) {
  return h("button", { type: "button", "data-key": key, onclick: (event) => pick[kind](key, event) },
    h("span", { className: mono ? "mono" : "" }, text),
    h("span", { className: "length" }, Object.keys(FATES).map((fate) => h("i", { "data-action": fate }))),
    h("b"));
}

function setBar(node, sums, { most, whole, name, on = null }) {
  const [, bar, number] = node.children;
  bar.style.width = `${(sums.all / most) * 100}%`;
  for (const part of bar.children) {
    part.hidden = !sums[part.dataset.action];
    part.style.flexGrow = sums[part.dataset.action];
  }
  number.textContent = amount(sums.all);
  if (on !== null) node.ariaPressed = String(on);
  says.set(node, { name, sums, whole });
}

/** One bar for each row, all of them measured by the longest. Together they are what is counted in this chart. */
function bars(kind, { rows, more = null }, look) {
  let whole = 0, most = 1;
  for (const { all } of counted[kind].values()) {
    whole += all;
    most = Math.max(most, all);
  }
  const nodes = keep(kind, rows.map(([key]) => key), (key) => newBar(kind, key, look(key).text, look(key).mono));
  rows.forEach(([key, sums], i) => setBar(nodes[i], sums, { most, whole, name: key, ...look(key) }));
  fill(charts[kind].content, [...nodes, more].filter(Boolean));
}

/* The round one */

const colours = new Map(); // a tool keeps its colour for as long as the scan is on the page
let coloured = null;

function colour(tools) {
  if (coloured !== scan.id) colours.clear();
  coloured = scan.id;
  const used = new Set(tools.map((tool) => colours.get(tool)));
  const free = [...Array(SLICES).keys()].filter((slot) => !used.has(slot));
  for (const tool of tools) {
    if (colours.has(tool)) continue;
    const slot = free.shift();
    for (const [other, its] of colours) if (its === slot) colours.delete(other);
    colours.set(tool, slot);
  }
}

const at = (angle, radius) => `${(50 + radius * Math.sin(angle)).toFixed(2)} ${(50 - radius * Math.cos(angle)).toFixed(2)}`;
const WHOLE = "M50 0A50 50 0 0 1 50 100A50 50 0 0 1 50 0ZM50 15A35 35 0 0 0 50 85A35 35 0 0 0 50 15Z";
function ring(from, to) {
  const long = to - from > Math.PI ? 1 : 0;
  return `M${at(from, 50)}A50 50 0 ${long} 1 ${at(to, 50)}L${at(to, 35)}A35 35 0 ${long} 0 ${at(from, 35)}Z`;
}

const svg = (tag, props) => {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(props)) node.setAttribute(key, value);
  return node;
};

const middle = h("p", { className: "middle", ariaHidden: "true" }, h("b"), h("span"));
const round = svg("svg", { viewBox: "0 0 100 100", "aria-hidden": "true" }); // the list beside it says the same
const legend = h("div", { className: "legend" });
const pie = h("div", { className: "pie" }, h("div", { className: "round" }, round, middle), legend);
round.addEventListener("click", (event) => {
  const { key } = event.target.dataset;
  if (key && key !== OTHERS) pick.tools(key);
});

/** The biggest tools, and the chosen one if it is not among them. All others share a grey slice, unless there is only one. */
function slicesOf(all) {
  if (all.length <= SLICES + 1) return { slices: all, others: [] };
  const top = all.slice(0, SLICES), chosen = all.find(([tool]) => tool === filter.tool);
  if (chosen && !top.includes(chosen)) top.splice(-1, 1, chosen);
  const others = all.filter((one) => !top.includes(one)), together = none();
  for (const [, sums] of others) for (const key of Object.keys(together)) together[key] += sums[key];
  return { slices: [...top, [OTHERS, together]], others };
}

function drawPie() {
  const { rows, rest, more } = ranking("tools", "chart-tools", SLICES), all = [...rows, ...rest];
  const { slices, others } = slicesOf(all);
  const whole = all.reduce((sum, [, sums]) => sum + sums.all, 0);
  colour(slices.slice(0, SLICES).map(([tool]) => tool));
  const nameOf = (tool) => (tool === OTHERS ? `${others.length} others` : label(tool));
  const slotOf = (tool) => (slices.some(([key]) => key === tool) ? colours.get(tool) : undefined) ?? "";

  const free = 2 * Math.PI - (slices.length > 1 ? slices.length * GAP : 0);
  const sizes = slices.map(([, sums]) => Math.max((sums.all / whole) * free, SLIVER)), scale = free / sizes.reduce((sum, size) => sum + size, 0);
  const paths = keep("slices", slices.map(([tool]) => tool), (tool) => svg("path", { "data-key": tool }));
  let angle = GAP / 2;
  slices.forEach(([tool, sums], i) => {
    paths[i].setAttribute("d", slices.length === 1 ? WHOLE : ring(angle, angle + sizes[i] * scale));
    paths[i].setAttribute("data-slot", slotOf(tool));
    angle += sizes[i] * scale + GAP;
    says.set(paths[i], { name: nameOf(tool), sums, whole });
  });
  fill(round, paths);

  const listed = rest.length ? slices : rows;
  const names = keep("legend", listed.map(([tool]) => tool), (tool) => h("button", { type: "button", "data-key": tool, disabled: tool === OTHERS, onclick: () => pick.tools(tool) }, h("i"), h("span"), h("b"), h("small")));
  listed.forEach(([tool, sums], i) => {
    const [swatch, name, number, share] = names[i].children;
    swatch.dataset.slot = slotOf(tool);
    name.textContent = nameOf(tool);
    number.textContent = amount(sums.all);
    share.textContent = percent(sums.all, whole);
    if (tool !== OTHERS) names[i].ariaPressed = String(filter.tool === tool);
    says.set(names[i], { name: nameOf(tool), sums, whole });
  });
  fill(legend, [...names, more].filter(Boolean));
  light();
}

let pointed = null;
/** The slice in the middle: the one the mouse is on, else the chosen tool, else the biggest. */
function light(key = pointed) {
  pointed = key;
  const paths = [...round.children], wanted = paths.find((path) => path.dataset.key === (pointed ?? filter.tool));
  for (const node of [...paths, ...legend.querySelectorAll("[data-key]")]) node.classList.toggle("off", Boolean(wanted) && node.dataset.key !== wanted.dataset.key);
  const shown = wanted ?? paths[0];
  if (!shown) return;
  const { name, sums, whole } = says.get(shown);
  middle.children[0].textContent = percent(sums.all, whole);
  middle.children[1].textContent = name;
}
pie.addEventListener("pointerover", ({ target }) => light(target.closest("[data-key]")?.dataset.key ?? null));
pie.addEventListener("pointerleave", () => light(null));

/* What stands behind a bar or a slice */

const tip = h("div", { id: "tip", className: "tip", role: "tooltip", hidden: true });
let told = null;

function tell(node) {
  told?.removeAttribute("aria-describedby");
  told = node;
  tip.hidden = !node;
  if (!node) return;
  node.setAttribute("aria-describedby", "tip");
  const { name, sums, whole } = says.get(node);
  tip.replaceChildren(h("p", {}, h("b", {}, name)), h("p", {}, `${amount(sums.all)} of ${amount(whole)} results, ${percent(sums.all, whole)}`),
    h("ul", {}, Object.entries(FATES).filter(([fate]) => sums[fate]).map(([fate, words]) => h("li", {}, h("i", { "data-action": fate }), h("b", {}, amount(sums[fate])), words[sums[fate] === 1 ? 0 : 1]))));
}

/** Put it below a point of the window, or above it when there is no room. */
function place(x, y, below) {
  const { width, height } = tip.getBoundingClientRect(), space = 8;
  tip.style.left = `${Math.max(space, Math.min(x, innerWidth - width - space))}px`;
  tip.style.top = `${y + below + height + space > innerHeight ? Math.max(space, y - height - space) : y + below}px`;
}

const node = h("section", { className: "charts", ariaLabel: "The results in charts" });
function follow({ pointerType, target, clientX, clientY }) {
  if (pointerType === "touch") return;
  const over = target.closest("[data-key]"), on = says.has(over) ? over : null;
  if (on !== told) tell(on);
  if (on) place(clientX + 14, clientY, 18);
}
node.addEventListener("pointerover", follow); // also when a click has moved something else under the mouse
node.addEventListener("pointermove", follow);
node.addEventListener("pointerleave", () => tell(null));
function placeAt(target) {
  const { left, top, height } = target.getBoundingClientRect();
  place(left, top, height + 4);
}
node.addEventListener("focusin", ({ target }) => {
  if (!says.has(target) || !target.matches(":focus-visible")) return;
  tell(target);
  placeAt(target);
});
node.addEventListener("focusout", () => tell(null));
node.addEventListener("keydown", (event) => event.key === "Escape" && told && (tell(null), event.stopPropagation()));
addEventListener("scroll", () => {
  if (told?.matches(":focus-visible")) placeAt(told); // the browser has scrolled to it
  else if (told) tell(null);
}, { capture: true, passive: true });

/* All of them */

function chart(kind, title, content = h("div", { className: "bars" })) {
  const part = h("figure", { "data-chart": kind }, h("figcaption", {}, title), content);
  node.append(part);
  return { part, title: part.firstChild, content };
}
const charts = {
  tools: chart("tools", "Results by tool", pie), folders: chart("folders", "Results by folder"),
  types: chart("types", "Results by file type"), sure: chart("sure", "Results by confidence"),
};

/** Draw what the lists at the side have counted, in a part of the page. */
export function showCharts(where) {
  if (node.parentNode !== where) where.append(node);
  if (!tip.isConnected) document.body.append(tip);
  for (const [kind, { part }] of Object.entries(charts)) part.hidden = ![...counted[kind].values()].some((sums) => sums.all);
  if (!charts.tools.part.hidden) drawPie();

  fill(charts.folders.title, filter.folder ? [iconButton("left", "One folder up", oneUp, { "data-key": "up" }), h("span", {}, "Results in ", h("span", { className: "mono" }, filter.folder))] : ["Results by folder"]);
  if (filter.folder) charts.folders.part.hidden = false; // the way back is here
  bars("folders", ranking("folders", "chart-folders"), (folder) => ({ text: folder.slice(filter.folder.length), mono: true }));
  bars("types", ranking("types", "chart-types"), (type) => ({ text: type, mono: type[0] === ".", on: filter.types.has(type) }));
  charts.types.content.classList.toggle("some", filter.types.size > 0);
  bars("sure", { rows: [...counted.sure] }, (level) => ({ text: LEVELS[level], name: LEVELS[level], on: filter.sure.has(level) }));
  charts.sure.content.classList.add("some");

  if (told) tell(told.isConnected ? told : null);
}
