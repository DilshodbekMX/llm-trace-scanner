// Which folder to scan, and what to look for in it.

import { $, amount, complain, date, fill, h, iconButton, keep, nameOf, plainButton, plural } from "./dom.js";
import { api, ask, store } from "./api.js";
import { info, label, scan } from "./state.js";

export const chosenTools = new Set();
export const chosenPath = () => $("path").value.trim();
export const skipped = () => $("exclude").value.split(",").map((item) => item.trim()).filter(Boolean);

/* Recent folders */

const recent = { folders: [], open: () => {}, opening: "", asking: "" };
export const lastFolder = () => recent.folders[0]?.path ?? "";

/** The folders whose results the scanner has kept, and those that only this browser knows from before it did that. */
export function loadRecent() {
  const known = store.get("recent", []), kept = info.recent ?? [];
  recent.folders = [...kept.map((entry) => ({ ...entry, exclude: entry.exclude.join(", ") })), ...known.filter(({ path }) => !kept.some((entry) => entry.path === path))].slice(0, 8);
  showRecent();
}

function setFolders(folders) {
  recent.folders = folders;
  store.set("recent", folders.map(({ path, exclude, clean, sentences, reported }) => ({ path, exclude, clean, sentences, reported })));
  showRecent();
}

/** Put a folder on top of the list. */
export function remember(path) {
  const before = recent.folders.find((entry) => entry.path === path);
  setFolders([{ ...before, path, exclude: $("exclude").value.trim() }, ...recent.folders.filter((entry) => entry !== before)].slice(0, 8));
}

/** What the last scan of a folder has found, unless the user has just taken it off the list. */
export const rememberResults = (path, result) => setFolders(recent.folders.map((entry) => (entry.path === path ? { ...entry, ...result } : entry)));

async function forget(path) {
  recent.asking = "";
  setFolders(recent.folders.filter((entry) => entry.path !== path));
  if (info.recent) await api("drop", { path }).catch(complain);
}

/** When the results of a folder were found, if they are still there. */
export const scannedAt = (path) => recent.folders.find((entry) => entry.path === path)?.when;

/** Say which folder is being opened. */
export function showOpening(path) {
  recent.opening = path;
  showRecent();
}

const newFolder = (path) => h("button", { type: "button", className: "folder", "data-key": path, onclick: () => recent.open(path) },
  h("b", {}, nameOf(path)), h("i"), h("span", { className: "note" }, h("bdi", {}, path.slice(0, -nameOf(path).length - 1))));

function newEntry(path) {
  const question = () => { recent.asking = path; showRecent(); $("recent-list").querySelector(".asks button").focus(); };
  return h("li", {}, newFolder(path), iconButton("close", `Forget ${nameOf(path)}`, question, { "data-key": `forget ${path}` }));
}

const newQuestion = (key) => {
  const path = key.slice(1), keepIt = () => {
    recent.asking = "";
    showRecent();
    [...$("recent-list").querySelectorAll("[data-key]")].find((node) => node.dataset.key === path).focus();
  };
  return h("li", { className: "asks", onkeydown: (event) => { if (event.key === "Escape") { event.stopPropagation(); keepIt(); } } }, h("p", {}, `Forget ${nameOf(path)} and what its scan has found?`),
    h("button", { type: "button", onclick: keepIt }, "Keep"), h("button", { type: "button", onclick: () => forget(path) }, "Forget"));
};

function showRecent() {
  const { folders, asking, opening } = recent;
  $("recent").hidden = !folders.length;
  const items = keep("recent", folders.map(({ path }) => (path === asking ? `?${path}` : path)), (key) => (key[0] === "?" ? newQuestion(key) : newEntry(key)));
  folders.forEach(({ path, clean, sentences, reported, when, stopped }, i) => {
    if (path === asking) return;
    const [folder, cross] = items[i].children, found = clean === undefined ? "" : `${amount(clean)} to clean, ${amount(sentences)} inside sentences, ${amount(reported)} only reported`;
    folder.children[1].textContent = found && amount(clean + sentences + reported);
    folder.title = [path, found, when && `Scanned ${date(when * 1000)}${stopped ? ", not to the end" : ""}`].filter(Boolean).join("\n");
    folder.disabled = scan.running && path !== scan.root && path !== opening;
    cross.hidden = scan.running && path === scan.root;
    folder.ariaBusy = String(path === opening);
    folder.setAttribute("aria-current", String(path === scan.root));
  });
  fill($("recent-list"), items);
}

/** Put a folder into the form, with what was skipped in its last scan and which tools it was about. */
export function fillIn(path, { exclude = "", tools = null } = recent.folders.find((entry) => entry.path === path) ?? {}) {
  $("path").value = path;
  $("exclude").value = exclude;
  if (tools) {
    chosenTools.clear();
    for (const tool of tools) chosenTools.add(tool);
    nameTools($("tools-button"), chosenTools);
  }
  pathChanged();
}

/* What the form says */

function pathChanged() {
  showButton();
  showApplied();
  dispatchEvent(new Event("projectchange"));
}

export function showButton() {
  const again = scan.root && scan.root === chosenPath();
  const button = $("go");
  button.firstElementChild.textContent = scan.running ? (scan.stopping ? "Stopping" : scan.opening ? "Cancel" : "Stop") : again ? "Scan again" : "Scan";
  button.classList.toggle("primary", !scan.running && !again);
  button.disabled = scan.running && scan.stopping;
}

/** Say which settings the scan is going to use, and whether there are results of an earlier one. */
export async function showApplied() {
  const path = chosenPath();
  const node = $("applied");
  if (!path) return node.replaceChildren();
  let parts;
  try {
    const { config, problem } = await ask("config", { path });
    if (path !== chosenPath()) return;
    parts = problem ? ["there is a mistake in the file"] : [config.respect_gitignore && ".gitignore on", config.exclude?.length && `${config.exclude.length} skipped`,
      config.llms?.length && plural(config.llms.length, "tool"), config.custom_phrases?.length && plural(config.custom_phrases.length, "own phrase"),
      config.custom_patterns?.length && plural(config.custom_patterns.length, "own pattern")].filter(Boolean);
  } catch {
    return node.replaceChildren();
  }
  const when = path !== scan.root && scannedAt(path);
  node.replaceChildren(h("a", { href: "#settings" }, "Settings"), `: ${parts.join(", ") || "default"}`,
    ...(when ? [h("br"), `Scanned ${date(when * 1000)}. `, plainButton("Show the results", () => recent.open(path))] : []));
}

async function suggestFolders() {
  const typed = $("path").value;
  if (!/^[/~]/.test(typed)) return;
  const { folders } = await ask("folders", { path: typed }).catch(() => ({ folders: [] }));
  if (typed === $("path").value) $("folders").replaceChildren(...folders.map((value) => h("option", { value })));
}

async function browse() {
  $("browse").disabled = true;
  try {
    const { path } = await ask("browse", { path: chosenPath() });
    if (path) fillIn(path, { exclude: $("exclude").value });
  } catch (error) {
    complain(error);
  } finally {
    $("browse").disabled = false;
  }
}

/* Menus */

/** Open a menu right below its button. */
export function placeMenu(menu, button) {
  menu.addEventListener("toggle", (event) => {
    if (event.newState !== "open") return;
    const at = button.getBoundingClientRect();
    menu.style.top = `${Math.max(8, Math.min(at.bottom + 4, innerHeight - menu.offsetHeight - 8))}px`;
    menu.style.left = `${Math.max(8, Math.min(at.left, innerWidth - menu.offsetWidth - 8))}px`;
    menu.querySelector("input")?.focus();
  });
}

export function nameTools(button, chosen) {
  const [first] = chosen;
  button.firstElementChild.textContent = !chosen.size ? "All tools" : chosen.size === 1 ? label(first) : `${chosen.size} tools`;
}

/** Let the user pick some of the tools. Picking none means all of them. */
export function toolMenu(menu, button, chosen, changed = () => {}) {
  const options = h("div", { className: "options" });
  const search = h("input", { type: "search", placeholder: "Find a tool", ariaLabel: "Find a tool", oninput: render });
  function render() {
    const wanted = search.value.trim().toLowerCase();
    options.replaceChildren(...info.tools.filter((tool) => `${tool.label} ${tool.id}`.toLowerCase().includes(wanted)).map((tool) =>
      h("label", {}, h("input", { type: "checkbox", checked: chosen.has(tool.id), onchange: (event) => {
        if (event.target.checked) chosen.add(tool.id);
        else chosen.delete(tool.id);
        nameTools(button, chosen);
        changed();
      } }), tool.label)));
  }
  menu.replaceChildren(h("div", { className: "search" }, search), plainButton("Look for all tools", () => { chosen.clear(); render(); nameTools(button, chosen); changed(); }), options);
  menu.addEventListener("beforetoggle", (event) => event.newState === "open" && render());
  placeMenu(menu, button);
}

/** Gets the function that shows the results of a recent folder. */
export function startForm(open) {
  recent.open = open;
  toolMenu($("tools-menu"), $("tools-button"), chosenTools);
  $("path").addEventListener("change", pathChanged);
  $("path").addEventListener("input", () => { showButton(); suggestFolders(); });
  $("browse").addEventListener("click", browse);
}
