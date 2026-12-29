// The filters at the side. Each one counts what the others let through.

import { $, amount, fill, h, icon, plainButton } from "./dom.js";
import { VIEWS, filter, label, passes, scan, setFilter, setSure } from "./state.js";

const FEW = 8;
const all = { tools: false, folders: false };

function facet({ key, text, count, most, on, run, mono = false }) {
  const bar = h("i");
  bar.style.width = `${(count / most) * 100}%`;
  return h("button", { type: "button", className: "facet", "data-key": key, title: text, ariaPressed: String(on), onclick: run },
    bar, h("span", { className: mono ? "mono" : "" }, text), h("b", {}, amount(count)));
}

/** The folder right below the chosen one that a finding is in. */
function folderOf(path) {
  const at = path.indexOf("/", filter.folder.length);
  return at >= 0 && at < path.length - 1 ? path.slice(0, at + 1) : null;
}

function tally() {
  const tools = new Map(), folders = new Map(), sure = { high: 0, medium: 0, low: 0 };
  const add = (map, key) => key && map.set(key, (map.get(key) ?? 0) + 1);
  scan.findings.forEach((finding, index) => {
    if (scan.hidden.has(index)) return;
    const ok = passes(finding);
    if (!ok.text) return;
    if (ok.folder && ok.sure) add(tools, finding.llm);
    if (ok.folder && ok.sure && ok.tool) add(folders, folderOf(finding.path));
    if (ok.folder && ok.tool) sure[finding.confidence]++;
  });
  return { tools, folders, sure };
}

function ranking(kind, counts, row) {
  const sorted = [...counts].sort(([a, x], [b, y]) => y - x || a.localeCompare(b));
  const shown = all[kind] || sorted.length <= FEW + 1 ? sorted : sorted.slice(0, FEW);
  const more = sorted.length > FEW + 1 && plainButton(all[kind] ? "Show fewer" : `Show all ${sorted.length}`, () => { all[kind] = !all[kind]; setFilter({}); });
  return [...shown.map(([key, count]) => row(key, count, sorted[0][1])), more].filter(Boolean);
}

export function renderFacets(views) {
  const { tools, folders, sure } = tally();

  fill($("views"), Object.entries(VIEWS).map(([name, view]) => h("button", {
    type: "button", className: "facet", "data-key": name, "aria-current": String(name === filter.view), onclick: () => setFilter({ view: name, picked: true }),
  }, icon(view.icon), h("span", {}, view.title), h("b", {}, amount(views[name])))));

  $("tools-facet").hidden = !tools.size;
  fill($("by-tool"), ranking("tools", tools, (tool, count, most) => facet({
    key: tool, text: label(tool), count, most, on: filter.tool === tool, run: () => setFilter({ tool: filter.tool === tool ? null : tool, picked: false }),
  })));

  $("folders-facet").hidden = !folders.size && !filter.folder;
  const up = filter.folder && h("button", { type: "button", className: "facet", "data-key": "up", title: "One folder up", onclick: () => setFilter({ folder: filter.folder.replace(/[^/]*\/$/, ""), picked: false }) },
    icon("left"), h("span", { className: "mono" }, filter.folder));
  fill($("by-folder"), [up, ...ranking("folders", folders, (folder, count, most) => facet({
    key: folder, text: folder.slice(filter.folder.length), count, most, on: false, mono: true, run: () => setFilter({ folder, picked: false }),
  }))].filter(Boolean));

  fill($("sure"), Object.entries(sure).map(([level, count]) => h("label", {
    className: "facet", title: level === "low" ? "The name of a tool or model appears. That alone proves nothing." : null,
  }, h("input", { type: "checkbox", value: level, "data-key": level, checked: filter.sure.has(level), onchange: (event) => setSure(level, event.target.checked) }),
    h("span", {}, level === "low" ? "Low, names only" : level === "medium" ? "Medium" : "High"), h("b", {}, amount(count)))));
}
