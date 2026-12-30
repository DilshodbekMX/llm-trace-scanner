// Which folder to scan, and what to look for in it.

import { $, amount, complain, fill, h, nameOf, plainButton, plural } from "./dom.js";
import { ask, store } from "./api.js";
import { info, label, scan } from "./state.js";

export const chosenTools = new Set();
export const chosenPath = () => $("path").value.trim();
export const skipped = () => $("exclude").value.split(",").map((item) => item.trim()).filter(Boolean);

/* Recent folders */

export function remember(path, result = {}) {
  const recent = store.get("recent", []);
  const before = recent.find((entry) => entry.path === path);
  store.set("recent", [{ ...before, path, exclude: $("exclude").value.trim(), ...result }, ...recent.filter((entry) => entry !== before)].slice(0, 8));
  renderRecent();
}

function renderRecent() {
  const recent = store.get("recent", []);
  $("recent").hidden = !recent.length;
  fill($("recent-list"), recent.map(({ path, exclude, clean, sentences, reported }) => h("li", {}, h("button", {
    type: "button", "data-key": path, onclick: () => { fillIn(path, exclude); $("go").focus(); },
    title: `${path}${clean === undefined ? "" : `\nLast scan: ${amount(clean)} to clean, ${amount(sentences)} inside sentences, ${amount(reported)} only reported`}`,
  }, h("b", {}, nameOf(path)), clean === undefined ? null : h("i", {}, amount(clean + sentences + reported)),
  h("span", { className: "note" }, h("bdi", {}, path.slice(0, -nameOf(path).length - 1)))))));
}

export function fillIn(path, exclude = "") {
  $("path").value = path;
  $("exclude").value = exclude;
  pathChanged();
}

/* What the form says */

export function pathChanged() {
  showButton();
  showApplied();
  dispatchEvent(new Event("projectchange"));
}

export function showButton() {
  const again = scan.root && scan.root === chosenPath();
  const button = $("go");
  button.firstElementChild.textContent = scan.running ? (scan.stopping ? "Stopping" : "Stop") : again ? "Scan again" : "Scan";
  button.classList.toggle("primary", !scan.running && !again);
  button.disabled = scan.running && scan.stopping;
}

/** Say which saved settings the scan is going to use. */
export async function showApplied() {
  const path = chosenPath();
  const node = $("applied");
  node.replaceChildren();
  if (!path) return;
  let text;
  try {
    const { exists, config, problem } = await ask("config", { path });
    if (path !== chosenPath()) return;
    const parts = [config.respect_gitignore && ".gitignore on", config.exclude?.length && `${config.exclude.length} skipped`,
      config.llms?.length && plural(config.llms.length, "tool"), config.custom_phrases?.length && plural(config.custom_phrases.length, "own phrase"),
      config.custom_patterns?.length && plural(config.custom_patterns.length, "own pattern")].filter(Boolean);
    text = problem ? "The settings file has a mistake. " : exists ? `Saved settings: ${parts.join(", ") || "defaults"}. ` : "No saved settings. ";
  } catch {
    return;
  }
  node.append(text, h("a", { href: "#settings" }, "Settings"));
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
    if (path) fillIn(path, $("exclude").value);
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

export function startForm() {
  renderRecent();
  toolMenu($("tools-menu"), $("tools-button"), chosenTools);
  $("path").addEventListener("change", pathChanged);
  $("path").addEventListener("input", () => { showButton(); suggestFolders(); });
  $("browse").addEventListener("click", browse);
}
