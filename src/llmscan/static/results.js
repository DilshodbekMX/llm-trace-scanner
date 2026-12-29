// The list of results: what is in it, what is ticked and which one is open.

import { $, amount, complain, h, icon, nameOf, notice, pathParts, plainButton, plural, quiet, split } from "./dom.js";
import { api, ask } from "./api.js";
import { about, showDetail, showSummary } from "./detail.js";
import { renderFacets } from "./facets.js";
import { VIEWS, cleanable, filter, label, onFilter, passes, scan, setFilter, setSure, viewOf } from "./state.js";

const PAGE = 150; // results added to the page at a time
const wide = matchMedia("(min-width: 84.01rem)"); // there is room for the open result beside the list
const smooth = () => (matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth");

const list = { visible: { clean: [], sentences: [], reported: [] }, rendered: 0, groups: new Map(), current: null };
const shownNow = () => list.visible[filter.view];
const matches = (index) => !scan.hidden.has(index) && Object.values(passes(scan.findings[index])).every(Boolean);
const rowOf = (index) => $("groups").querySelector(`.row[data-index="${index}"]`);

/** Everything that is ticked and passes the filters, whichever view is open. */
export const chosen = () => [...list.visible.clean, ...list.visible.sentences].filter((index) => !scan.kept.has(index));

/** How many results of each kind there are, not counting those that only name a tool. */
export function totals() {
  const sums = { clean: 0, sentences: 0, reported: 0, names: 0 };
  scan.findings.forEach((f, index) => { if (!scan.hidden.has(index)) sums[f.confidence === "low" ? "names" : viewOf(f)]++; });
  return sums;
}

export function resetResults() {
  Object.assign(filter, { view: "clean", picked: false, text: "", tool: null, folder: "" });
  $("search").value = "";
  list.visible = { clean: [], sentences: [], reported: [] };
  list.current = null;
  resetRows();
  showResults(false);
}

export function showResults(on) {
  $("results").hidden = $("views-facet").hidden = $("facets").hidden = !on;
}

export function addFindings(found) {
  if (!found.length) return;
  for (const finding of found) {
    const index = scan.findings.push(finding) - 1;
    if (finding.action === "suggest") scan.kept.add(index);
    if (matches(index)) list.visible[viewOf(finding)].push(index);
  }
  showResults(true);
  chooseView();
  if (list.rendered < PAGE) renderMore(PAGE - list.rendered);
  renderCounts();
  if (list.current === null) showSummary();
}

/** Until the user picks a view, show the first one that has something in it. */
function chooseView() {
  if (filter.picked || shownNow().length) return;
  const view = Object.keys(VIEWS).find((name) => list.visible[name].length);
  if (!view || view === filter.view) return;
  filter.view = view;
  resetRows();
}

function resetRows() {
  list.rendered = 0;
  list.groups = new Map();
  $("groups").replaceChildren();
}

export function renderList() {
  list.visible = { clean: [], sentences: [], reported: [] };
  resetRows();
  scan.findings.forEach((finding, index) => matches(index) && list.visible[viewOf(finding)].push(index));
  chooseView();
  renderMore();
  renderCounts();
  const at = shownNow().indexOf(list.current);
  if (wide.matches && at >= 0 && at < list.rendered) open(list.current);
  else closeCurrent();
}
onFilter(renderList);

/** The scan is over: show what can be cleaned first, unless the user has already started to look at something else. */
export function settle() {
  const first = Object.keys(VIEWS).find((name) => list.visible[name].length);
  if (first && first !== filter.view && !filter.picked && list.current === null && scrollY < 100) return setFilter({ view: first });
  renderCounts();
  if (list.current === null) showSummary();
}
wide.addEventListener("change", renderList);

const watcher = new IntersectionObserver((entries) => entries.some((e) => e.isIntersecting) && renderMore(), { rootMargin: "600px" });

function renderMore(count = PAGE) {
  const visible = shownNow();
  const until = Math.min(list.rendered + count, visible.length);
  for (; list.rendered < until; list.rendered++) addRow(visible[list.rendered]);
  $("more").hidden = list.rendered >= visible.length;
  watcher.unobserve($("more"));
  watcher.observe($("more"));
}

function addRow(index) {
  const finding = scan.findings[index];
  let group = list.groups.get(finding.path);
  if (!group) {
    group = { node: h("section", { className: "group" }), indexes: [], head: null };
    list.groups.set(finding.path, group);
    $("groups").append(group.node);
  }
  if (finding.category !== "file" && !group.total) {
    group.total = h("span", { className: "note" });
    if (cleanable(index)) group.head = h("input", { type: "checkbox", ariaLabel: `Clean ${finding.path}`, onchange: (event) => choose(group.indexes, event.target.checked) });
    group.node.append(h("header", { className: "filehead" }, group.head, h("h3", { className: "path" }, pathParts(finding.path)), group.total));
  }
  group.indexes.push(index);
  group.node.append(resultRow(index, finding));
  updateGroup(group);
}

function updateGroup(group) {
  if (!group.total) return;
  const only = group.indexes.length === 1;
  group.node.classList.toggle("single", only); // then the tick at the file is enough
  group.total.textContent = only ? "" : plural(group.indexes.length, "trace");
  if (!group.head) return;
  const on = group.indexes.filter((index) => !scan.kept.has(index)).length;
  group.head.checked = on > 0;
  group.head.indeterminate = on > 0 && on < group.indexes.length;
}

function resultRow(index, f) {
  const box = cleanable(index)
    ? h("input", { type: "checkbox", checked: !scan.kept.has(index), "data-tick": index, ariaLabel: `Clean ${f.match ?? f.path}`, onchange: (event) => choose([index], event.target.checked) })
    : null;
  const what = about(f);
  const [before, trace, after] = split(f.match ?? nameOf(f.path), f.highlight ?? [0, Infinity]);
  return h("div", { className: `row${f.category === "file" ? " file" : ""}${scan.running ? " arrived" : ""}`, "data-index": index }, box,
    h("button", { type: "button", className: "open", ariaExpanded: wide.matches ? null : "false", onclick: () => open(index) },
      f.category === "file"
        ? h("span", { className: "path mono" }, icon(f.path.endsWith("/") ? "folder" : "file"), h("span", {}, pathParts(f.path)))
        : [h("span", { className: "where" }, f.line ?? "name"),
          h("span", { className: "text", title: f.match }, h("span", {}, h("bdi", {}, before, "\u200e")), h("mark", {}, trace), h("span", {}, after))],
      h("span", { className: "what", title: what }, what),
      icon("right")));
}

/* The open result */

const actions = { tick: choose, hide: accept };

/** Show a result beside the list, or below its row when there is no room beside it. */
function open(index, focus = false) {
  const row = rowOf(index);
  const button = row.querySelector(".open");
  list.current = index;
  if (focus) {
    button.focus({ preventScroll: true });
    row.scrollIntoView({ block: "nearest" });
  }
  if (wide.matches) {
    $("groups").querySelector('.open[aria-current="true"]')?.removeAttribute("aria-current");
    button.setAttribute("aria-current", "true");
    return showDetail($("detail"), index, { ...actions, step, close: closeCurrent });
  }
  if (focus) return;
  const shown = button.ariaExpanded === "true";
  button.ariaExpanded = String(!shown);
  if (shown) return row.nextElementSibling.remove();
  const detail = h("div", { className: "inline" });
  row.after(detail);
  showDetail(detail, index, actions).then(() => detail.scrollIntoView({ block: "nearest", behavior: smooth() }));
}

export function closeCurrent() {
  $("groups").querySelector('.open[aria-current="true"]')?.removeAttribute("aria-current");
  list.current = null;
  showSummary();
}

/** Go to the next result, or back with -1. */
export function step(by) {
  const visible = shownNow();
  const next = visible[visible.indexOf(list.current) + by];
  if (next === undefined) return;
  while (!rowOf(next)) renderMore();
  open(next, true);
}

export const isOpen = () => wide.matches && list.current !== null;
export const toggleCurrent = () => list.current !== null && cleanable(list.current) && choose([list.current], scan.kept.has(list.current));

/* Ticks */

export function choose(indexes, wanted) {
  for (const index of indexes) {
    if (!cleanable(index)) continue;
    if (wanted) scan.kept.delete(index);
    else scan.kept.add(index);
  }
  const changed = new Set(indexes);
  for (const box of $("results").querySelectorAll("input[data-tick]")) {
    if (changed.has(Number(box.dataset.tick))) box.checked = wanted;
  }
  for (const path of new Set(indexes.map((index) => scan.findings[index].path))) {
    const group = list.groups.get(path);
    if (group) updateGroup(group);
  }
  renderCounts();
}
export const chooseAll = (wanted) => choose(shownNow(), wanted);

export function renderCounts() {
  const here = shownNow();
  renderFacets(Object.fromEntries(Object.entries(list.visible).map(([name, visible]) => [name, visible.length])));
  $("results").dataset.view = filter.view;
  $("list-title").textContent = VIEWS[filter.view].title;
  $("list-note").textContent = VIEWS[filter.view].note;

  const own = filter.view === "reported" ? [] : here;
  const ticked = own.filter((index) => !scan.kept.has(index)).length;
  $("all").checked = ticked > 0;
  $("all").indeterminate = ticked > 0 && ticked < own.length;
  $("all").parentElement.hidden = !own.length;
  $("chosen").textContent = `${amount(ticked)} of ${amount(own.length)} ticked`;

  const wanted = chosen().length;
  $("review").textContent = wanted ? `Review ${plural(wanted, "change")}` : "Review changes";
  $("review").disabled = scan.running || !wanted;
  $("review").title = scan.running ? "You can clean when the scan is over" : "";
  $("export-button").disabled = scan.running;
  $("summary").textContent = scan.running ? "" : scan.summary;

  $("nothing").hidden = here.length > 0;
  $("nothing").textContent = filter.text || filter.tool || filter.folder || filter.sure.size < 2 ? "Nothing here matches the filters." : scan.running ? "Nothing here so far." : "Nothing here.";

  const names = filter.view !== "reported" || filter.sure.has("low") ? 0
    : scan.findings.filter((f, index) => f.confidence === "low" && !scan.hidden.has(index) && Object.entries(passes(f)).every(([key, ok]) => ok || key === "sure")).length;
  $("low-note").hidden = !names;
  if (names) {
    $("low-note").replaceChildren(`${plural(names, "more place", "more places")} with low confidence, mostly the name of a tool or model. That alone proves nothing. `,
      plainButton("Show them", () => setSure("low", true)));
  }

  const chip = (text, clear) => h("button", { type: "button", title: "Show everything again", onclick: () => setFilter(clear) }, text, icon("close"));
  $("filters").replaceChildren(...[filter.tool && chip(label(filter.tool), { tool: null }), filter.folder && chip(filter.folder, { folder: "" })].filter(Boolean));
}

/* Results that are no traces */

function hideAll(pairs, hidden) {
  scan.findings.forEach((f, index) => {
    if (!pairs.has(`${f.path}:${f.id}`)) return;
    if (hidden) scan.hidden.add(index);
    else scan.hidden.delete(index);
  });
  renderList();
}

async function accept(index) {
  const { path, id } = scan.findings[index];
  const pairs = new Set([`${path}:${id}`]);
  try {
    const { root, added } = await ask("accept", { scan: scan.id, selected: [index] });
    hideAll(pairs, true);
    notice(`${path} is hidden from now on for this rule. It was added to .llmscanignore.`, {
      action: { label: "Undo", run: () => api("forget", { path: root, lines: added }).then(() => { hideAll(pairs, false); quiet(); }, complain) },
    });
  } catch (error) {
    complain(error);
  }
}
