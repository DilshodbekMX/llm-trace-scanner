// Puts the page together: which part of it is open, its colours and its keys.

import { $, complain, h, keyOf } from "./dom.js";
import { ask, load, meta, store } from "./api.js";
import { fillIn, placeMenu, startForm } from "./form.js";
import { chooseAll, closeCurrent, editCurrent, isOpen, step, toggleCurrent } from "./results.js";
import { exportAs, review } from "./review.js";
import { startScan, stopScan } from "./scan.js";
import { loadSettings, startSettings } from "./settings.js";
import { info, knownTools, scan, setFilter } from "./state.js";

function showPage() {
  const pages = ["scan", "phrases", "settings", "about"];
  const wanted = location.hash.slice(1);
  const page = pages.includes(wanted) ? wanted : "scan";
  for (const name of pages) {
    $(`view-${name}`).hidden = name !== page;
    const link = document.querySelector(`nav a[href="#${name}"]`);
    if (name === page) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  $("side-facets").hidden = page !== "scan";
  scrollTo(0, 0);
  if (page === "settings") loadSettings();
  if (page === "phrases") showPhrases();
}

/** These are only loaded when they are looked at. */
async function showPhrases() {
  try {
    const { loadPhrases } = await load("./phrases.js");
    await loadPhrases();
  } catch (error) {
    $("phrases-for").textContent = error.message;
  }
}

/** The filters are at the side, or with the results when there is no room for a side. */
const sided = matchMedia("(min-width: 68.01rem)");
function placeFacets() {
  $(sided.matches ? "side-facets" : "main-views").append($("views-facet"));
  $(sided.matches ? "side-facets" : "main-facets").append($("facets"));
  $("facets").open = sided.matches;
}

function showTheme() {
  const theme = store.get("theme", null);
  if (theme) document.documentElement.dataset.theme = theme;
  else delete document.documentElement.dataset.theme;
  for (const input of $("theme").querySelectorAll("input")) input.checked = input.value === (theme ?? "");
}

function showKnownTools() {
  const wanted = $("known-search").value.trim().toLowerCase();
  const found = knownTools().filter((tool) => `${tool.label} ${tool.paths.join(" ")}`.toLowerCase().includes(wanted));
  $("known-tools").replaceChildren(...found.map((tool) => h("li", {}, h("h3", {}, tool.label),
    tool.paths.length ? tool.paths.map((path) => h("code", {}, path)) : h("span", { className: "note" }, "Only its name in the text"))));
}

function onKey(event) {
  if (document.querySelector("dialog[open], :popover-open")) return;
  const typing = event.target.matches("input:not([type=checkbox], [type=radio]), textarea, select");
  const results = !$("results").hidden && !$("view-scan").hidden;
  const inList = results && !typing && (event.target === document.body || event.target.closest("#results"));
  const run = event.key === "Enter" && (event.ctrlKey || event.metaKey) ? () => startScan()
    : event.ctrlKey || event.metaKey || event.altKey ? null
    : event.key === "Escape" && scan.running ? stopScan
    : event.key === "Escape" && results && !typing && isOpen() ? closeCurrent
    : event.key === "/" && !typing && results ? () => $("search").focus()
    : event.key === "ArrowDown" && inList ? () => step(1)
    : event.key === "ArrowUp" && inList ? () => step(-1)
    : keyOf(event) === "x" && inList ? toggleCurrent
    : keyOf(event) === "e" && inList ? editCurrent
    : null;
  if (!run) return;
  event.preventDefault();
  run();
}

showTheme();
placeFacets();
placeMenu($("export-menu"), $("export-button"));
startForm();

$("form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (scan.running) stopScan();
  else startScan();
});
$("search").addEventListener("input", (event) => setFilter({ text: event.target.value.trim().toLowerCase() }));
$("all").addEventListener("change", (event) => chooseAll(event.target.checked));
$("review").addEventListener("click", () => review());
$("replace-button").addEventListener("click", () => load("./replace.js").then(({ openReplace }) => openReplace()).catch(complain));
for (const button of $("export-menu").children) button.addEventListener("click", () => exportAs(button.dataset.format));
$("theme").addEventListener("change", (event) => { store.set("theme", event.target.value || null); showTheme(); });
$("known-search").addEventListener("input", showKnownTools);
sided.addEventListener("change", placeFacets);
addEventListener("hashchange", showPage);
addEventListener("projectchange", () => {
  if (!$("view-settings").hidden) loadSettings();
  if (!$("view-phrases").hidden) showPhrases();
});
addEventListener("keydown", onKey);

const [last] = store.get("recent", []);
fillIn(meta("start") || last?.path || "", meta("start") ? "" : last?.exclude);
Object.assign(info, await ask("info").catch((error) => { complain(error); return {}; }));
$("browse").hidden = !info.browse;
$("tools-title").textContent = `${knownTools().length} tools and shared files it knows`;
showKnownTools();
startSettings();
showPage();
if (!$("path").value) $("path").focus();
document.documentElement.dataset.ready = "";
