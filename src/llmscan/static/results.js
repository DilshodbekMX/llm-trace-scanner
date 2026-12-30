// The list of results: what is in it, what is ticked and which one is open.

import { $, amount, complain, fill, h, icon, keep, nameOf, notice, pathParts, plainButton, plural, quiet, split } from "./dom.js";
import { api, ask, load } from "./api.js";
import { about, brief, showDetail, showSummary, summary } from "./detail.js";
import { holdStill, renderFacets, thisFolder, typeChips } from "./facets.js";
import { EVERY_TYPE, VIEWS, cleanable, filter, filtering, label, onFilter, passes, scan, setFilter, setSure, viewOf, waits, wide } from "./state.js";

const PAGE = 150; // results added to the page at a time
const FEW = 30; // changed files that are replaced in the list one by one, so that it stays where it is
const smooth = () => (matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth");

const list = { visible: { clean: [], sentences: [], reported: [] }, rendered: 0, groups: new Map(), current: null, order: null };
const shownNow = () => list.visible[filter.view];
const matches = (index) => !scan.hidden.has(index) && Object.values(passes(scan.findings[index])).every(Boolean);
const rowOf = (index) => $("groups").querySelector(`.row[data-index="${index}"]`);

/** Everything that is ticked and passes the filters, whichever view is open. */
export const chosen = () => Object.values(list.visible).flat().filter((index) => !scan.kept.has(index));

/** How many results of each kind there are, not counting those that only name a tool. */
export function totals() {
  const sums = { clean: 0, sentences: 0, reported: 0, names: 0 };
  scan.findings.forEach((f, index) => { if (!scan.hidden.has(index)) sums[f.confidence === "low" ? "names" : viewOf(f)]++; });
  return sums;
}

export const NO_FILTERS = { text: "", tool: null, folder: "", here: false, types: EVERY_TYPE, phrase: null };

export function resetResults() {
  Object.assign(filter, NO_FILTERS, { view: "clean", picked: false });
  $("search").value = "";
  list.visible = { clean: [], sentences: [], reported: [] };
  list.current = list.order = null;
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
    if (waits(finding)) scan.kept.add(index);
    if (matches(index)) list.visible[viewOf(finding)].push(index);
  }
  showResults(true);
  chooseView();
  if (list.rendered < PAGE) renderMore(PAGE - list.rendered);
  renderCounts();
  overview();
}

/** The numbers and charts, unless an open result is in their place. */
const overview = () => { if (list.current === null || !wide.matches) showSummary(); };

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

/** The numbers of all results, with those of a file together and from its top to its end. */
function inOrder() {
  const first = new Map();
  scan.findings.forEach(({ path }, index) => first.has(path) || first.set(path, index));
  return Object.keys(scan.findings).map(Number).sort((a, b) => {
    const one = scan.findings[a], other = scan.findings[b];
    return first.get(one.path) - first.get(other.path) || (one.line ?? 0) - (other.line ?? 0) || (one.column ?? 0) - (other.column ?? 0) || a - b;
  });
}

export function renderList() {
  const release = holdStill();
  list.visible = { clean: [], sentences: [], reported: [] };
  resetRows();
  const add = (index) => matches(index) && list.visible[viewOf(scan.findings[index])].push(index);
  if (list.order) list.order.forEach(add);
  else scan.findings.forEach((_, index) => add(index)); // a scan finds them in this order
  chooseView();
  renderMore();
  renderCounts();
  const at = shownNow().indexOf(list.current);
  if (wide.matches && at >= 0 && at < list.rendered) open(list.current);
  else closeCurrent();
  release();
}
onFilter(renderList);

/** The scan is over: show what can be cleaned first, unless the user has already started to look at something else. */
export function settle() {
  const first = Object.keys(VIEWS).find((name) => list.visible[name].length);
  if (first && first !== filter.view && !filter.picked && list.current === null && scrollY < 100) return setFilter({ view: first });
  renderCounts();
  overview();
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
    group.node.append(h("header", { className: "filehead" }, h("h3", { className: "path" }, pathParts(finding.path)), group.total));
  }
  if (group.total && !group.head && cleanable(index)) {
    group.head = h("input", { type: "checkbox", ariaLabel: `Clean ${finding.path}`, onchange: (event) => choose(group.indexes, event.target.checked) });
    group.node.querySelector(".filehead").prepend(group.head);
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
  const all = group.indexes.filter(cleanable), on = all.filter((index) => !scan.kept.has(index)).length;
  group.head.checked = on > 0;
  group.head.indeterminate = on > 0 && on < all.length;
}

function resultRow(index, f) {
  const box = cleanable(index)
    ? h("input", { type: "checkbox", checked: !scan.kept.has(index), "data-tick": index, ariaLabel: `Clean ${f.match ?? f.path}`, onchange: (event) => choose([index], event.target.checked) })
    : null;
  const what = brief(f);
  const [before, trace, after] = split(f.match ?? nameOf(f.path), f.highlight ?? [0, Infinity]);
  return h("div", { className: `row${f.category === "file" ? " file" : ""}${scan.running && !scan.opening ? " arrived" : ""}`, "data-index": index }, box,
    h("button", { type: "button", className: "open", ariaExpanded: wide.matches ? null : "false", onclick: () => open(index) },
      f.category === "file"
        ? h("span", { className: "path mono" }, icon(f.path.endsWith("/") ? "folder" : "file"), h("span", {}, pathParts(f.path)))
        : [h("span", { className: "where" }, f.line ?? "name"),
          h("span", { className: "text", title: f.match }, h("span", {}, h("bdi", {}, before, "\u200e")), h("mark", {}, trace), h("span", {}, after))],
      h("span", { className: "what", title: about(f) }, what),
      icon("right")));
}

/* The open result */

const actions = { tick: choose, hide: accept, edit };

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

/** Edit the file of a result. */
async function edit(index) {
  const editor = await load("./editor.js").catch(complain);
  await editor?.edit(index);
  if (document.activeElement === document.body && list.current !== null) rowOf(list.current)?.querySelector(".open").focus({ preventScroll: true });
}
export const editCurrent = () => list.current !== null && edit(list.current);

export const openFinding = () => (list.current === null ? null : scan.findings[list.current]);

/** The files that have results, or only those in the list. */
export function filePaths(listed) {
  const indexes = listed ? Object.values(list.visible).flat() : [...scan.findings.keys()].filter((index) => scan.findings[index] && !scan.hidden.has(index));
  return [...new Set(indexes.map((index) => scan.findings[index].path))].filter((path) => !path.endsWith("/"));
}

/** Some files have changed. What is in them now takes the numbers of their earlier results, so that all others keep theirs. */
export function replaceFindings(paths, { found, gone }) {
  const old = new Map(paths.map((path) => [path, new Set()])), now = new Map(paths.map((path) => [path, []]));
  const same = (f) => `${f.path}\n${f.id}\n${f.match}`, kept = new Map();
  scan.findings.forEach((f, index) => {
    if (!old.has(f.path)) return;
    old.get(f.path).add(index);
    kept.set(same(f), scan.kept.has(index));
  });
  for (const { index, finding } of found) {
    now.get(finding.path)?.push(index);
    if (scan.findings[index] === finding) continue; // nothing has changed about it
    scan.findings[index] = finding;
    scan.hidden.delete(index);
    if (kept.get(same(finding)) ?? waits(finding)) scan.kept.add(index);
    else scan.kept.delete(index);
  }

  const at = shownNow().indexOf(list.current), few = paths.length <= FEW;
  if (few) for (const path of paths) replaceRows(path, [...old.get(path)], now.get(path).filter(matches));
  for (const index of gone) delete scan.findings[index]; // this leaves a hole, which forEach and filter pass over
  list.order = inOrder();
  if (!few) return renderList();
  chooseView();
  renderMore(list.rendered ? 0 : PAGE);
  renderCounts();
  overview();
  if (list.current === null || !paths.some((path) => old.get(path).has(list.current))) return;
  const next = shownNow()[Math.min(at, shownNow().length - 1)]; // when it is gone, the one after it is in its place
  if (wide.matches && next !== undefined && rowOf(next)) open(next);
  else closeCurrent();
}

/** Some results are new and some are gone, while the others in the same files are as they were. */
export function mergeFindings({ found, gone }) {
  const paths = new Set([...found.map(({ finding }) => finding.path), ...gone.map((index) => scan.findings[index].path)]);
  const now = new Map(found.map(({ index, finding }) => [index, finding])), lost = new Set(gone);
  scan.findings.forEach((finding, index) => { if (paths.has(finding.path) && !lost.has(index) && !now.has(index)) now.set(index, finding); });
  const all = [...now].map(([index, finding]) => ({ index, finding })).sort((a, b) => (a.finding.line ?? 0) - (b.finding.line ?? 0) || (a.finding.column ?? 0) - (b.finding.column ?? 0));
  replaceFindings([...paths], { found: all, gone });
}

/** Show the results that a file has now where its old ones were, and leave the rest of the list as it is. */
function replaceRows(path, old, now) {
  const pathOf = (index) => scan.findings[index].path, first = Math.min(...old, ...now);
  let rows, next;
  for (const [view, visible] of Object.entries(list.visible)) {
    const others = visible.filter((index) => !old.includes(index)), here = now.filter((index) => viewOf(scan.findings[index]) === view);
    let at = visible.findIndex((index) => old.includes(index));
    if (at < 0) { // none of them was here, so go by the order in which the scan came to the files
      at = others.findIndex((index, i) => index > first && others.findIndex((other) => pathOf(other) === pathOf(index)) === i);
      if (at < 0) at = others.length;
    }
    list.visible[view] = others.toSpliced(at, 0, ...here);
    if (view === filter.view) [rows, next] = [here, at < list.rendered ? others[at] : undefined];
  }

  const group = list.groups.get(path);
  if (!group) {
    if (next === undefined || !rows.length) return; // they are added when the list is scrolled to them
    list.rendered += rows.length;
    rows.forEach(addRow);
    list.groups.get(pathOf(next)).node.before(list.groups.get(path).node);
    return;
  }
  list.rendered += rows.length - group.indexes.length;
  group.node.replaceChildren();
  Object.assign(group, { indexes: [], head: null, total: null });
  rows.forEach(addRow);
  if (rows.length) return;
  group.node.remove();
  list.groups.delete(path);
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
  const shown = shownNow(), release = holdStill();
  renderFacets(Object.fromEntries(Object.entries(list.visible).map(([name, visible]) => [name, visible.length])));
  $("results").dataset.view = filter.view;
  $("list-title").textContent = VIEWS[filter.view].title;
  $("list-note").textContent = VIEWS[filter.view].note;

  const own = shown.filter(cleanable);
  const ticked = own.filter((index) => !scan.kept.has(index)).length;
  $("all").checked = ticked > 0;
  $("all").indeterminate = ticked > 0 && ticked < own.length;
  $("all").parentElement.hidden = !own.length;
  $("chosen").textContent = `${amount(ticked)} of ${amount(own.length)} ticked`;

  const wanted = chosen().length;
  $("review").textContent = wanted ? `Review ${plural(wanted, "change")}` : "Review changes";
  $("review").disabled = scan.running || !wanted;
  $("review").title = scan.running ? "You can clean when the scan is over" : "";
  $("export-button").disabled = $("replace-button").disabled = scan.running;
  if (!scan.running) document.title = scan.root ? `${plural(totals().clean, "trace")} to clean - ${nameOf(scan.root)}` : "LLM Trace Scanner";
  fill($("summary"), scan.running ? [] : summary());

  $("nothing").hidden = shown.length > 0;
  fill($("nothing"), filtering() ? ["Nothing here matches the filters. ", unfilter] : [scan.running ? "Nothing here so far." : "Nothing here."]);

  const names = filter.view !== "reported" || filter.sure.has("low") ? 0
    : scan.findings.filter((f, index) => f.confidence === "low" && !scan.hidden.has(index) && Object.entries(passes(f)).every(([key, ok]) => ok || key === "sure")).length;
  $("low-note").hidden = !names;
  if (names) {
    $("low-note").replaceChildren(`${plural(names, "more place", "more places")} with low confidence, mostly the name of a tool or model. That alone proves nothing. `,
      plainButton("Show them", () => setSure("low", true)));
  }

  const chips = new Map([
    filter.phrase && [`\u201c${filter.phrase.find}\u201d`, () => setFilter({ phrase: null })], filter.tool && [label(filter.tool), () => setFilter({ tool: null })],
    filter.here ? [thisFolder(), () => setFilter({ here: false })] : filter.folder && [filter.folder, () => setFilter({ folder: "" })], ...typeChips(),
  ].filter(Boolean));
  fill($("filters"), keep("chips", [...chips.keys()], (text) => h("button", { type: "button", title: "Take this filter away", "data-key": text, onclick: chips.get(text) }, text, icon("close"))));
  release();
}

const unfilter = plainButton("Show everything", () => {
  $("search").value = "";
  filter.sure.add("high").add("medium");
  setFilter(NO_FILTERS);
});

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
      actions: [{ label: "Undo", run: () => api("forget", { path: root, lines: added }).then(() => { hideAll(pairs, false); quiet(); }, complain) }],
    });
  } catch (error) {
    complain(error);
  }
}
