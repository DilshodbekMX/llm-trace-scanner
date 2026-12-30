// The settings of a project, which are kept in its .llmscanrc.json.

import { $, complain, copyButton, h, iconButton, plural, sentence } from "./dom.js";
import { api, ask } from "./api.js";
import { chosenPath, nameTools, showApplied, toolMenu } from "./form.js";
import { restore } from "./review.js";
import { info } from "./state.js";

const form = $("settings-form");
const project = { root: "", saved: {}, tools: new Set(), changed: false };

const select = (key, options, value) => h("select", { "data-key": key }, options.map((option) => h("option", { value: option, selected: option === value }, option || "default")));
const remove = (title, entry) => iconButton("close", title, () => { entry().remove(); changed(); });

function addPattern(pattern = {}) {
  const field = (text, control, className = "") => h("label", { className }, text, control);
  const entry = h("div", { className: "entry" },
    field("Name", h("input", { "data-key": "id", value: pattern.id ?? "", required: true, pattern: "[\\w.\\-]+", title: "Letters, digits, dots and dashes", spellcheck: false })),
    field("Tool", h("input", { "data-key": "llm", value: pattern.llm ?? "", placeholder: "custom", spellcheck: false })),
    field("Description", h("input", { "data-key": "description", value: pattern.description ?? "", placeholder: "Custom pattern" }), "long"),
    remove("Remove this pattern", () => entry),
    field("Regular expression", h("input", { "data-key": "regex", className: "mono", value: pattern.regex ?? "", required: true, spellcheck: false }), "wide"),
    field("When you clean", h("select", { "data-key": "action" }, [["report", "only report it"], ["strip", "remove the text"]].map(([value, text]) =>
      h("option", { value, selected: value === (pattern.action ?? "report") }, text))), "long"),
    field("Confidence", select("confidence", ["high", "medium", "low"], pattern.confidence ?? "medium")),
    field("Severity", select("severity", ["", ...info.severities], pattern.severity ?? "")));
  $("patterns").append(entry);
  return entry;
}

function addOverride(rule = "", level = "warn") {
  const entry = h("div", { className: "entry" },
    h("label", {}, "Rule", h("input", { "data-key": "rule", list: "rule-ids", className: "mono", value: rule, required: true, spellcheck: false })),
    h("label", {}, "Severity", select("level", info.severities, level)),
    remove("Remove this line", () => entry));
  $("overrides").append(entry);
  return entry;
}

/** What the form says now, in the words of the settings file. */
function collect() {
  const read = (entry) => Object.fromEntries([...entry.querySelectorAll("[data-key]")].map((control) => [control.dataset.key, control.value.trim()]).filter(([, value]) => value));
  const { llms, ...saved } = project.saved;
  return {
    ...saved,
    ...(llms || project.tools.size ? { llms: [...project.tools] } : {}),
    respect_gitignore: $("set-gitignore").checked,
    exclude: $("set-exclude").value.split("\n").map((line) => line.trim()).filter(Boolean),
    max_file_size: Math.round((Number($("set-size").value) || 2) * 1048576),
    custom_patterns: [...$("patterns").children].map(read),
    severity_overrides: Object.fromEntries([...$("overrides").children].map(read).filter(({ rule }) => rule).map(({ rule, level }) => [rule, level])),
  };
}

function status(text, bad = false) {
  $("settings-status").textContent = text;
  $("settings-status").classList.toggle("bad", bad);
}

function show(on) {
  project.changed = on;
  $("savebar").hidden = !on;
  $("config-preview").textContent = JSON.stringify(collect(), null, 2);
}

function changed() {
  status("Not saved yet.");
  show(true);
}

export async function loadSettings(discard = false) {
  if (project.changed && !discard) return; // nobody wants to type it all again
  const path = chosenPath();
  $("settings-body").hidden = !path;
  if (!path) {
    $("settings-for").textContent = "Settings belong to a project. Choose its folder on the Scan page first.";
    return;
  }
  try {
    const { root, exists, config, problem, accepted } = await ask("config", { path });
    Object.assign(project, { root, saved: config });
    project.tools.clear();
    for (const tool of config.llms ?? []) project.tools.add(tool);
    nameTools($("set-tools"), project.tools);
    $("settings-for").replaceChildren("For ", h("code", {}, root), exists ? ". The llm-scan command uses the same file." : ". The file is created when you save, and the llm-scan command uses it too.");
    $("set-gitignore").checked = config.respect_gitignore === true;
    $("set-exclude").value = (config.exclude ?? []).join("\n");
    $("set-size").value = config.max_file_size ? config.max_file_size / 1048576 : "";
    $("patterns").replaceChildren();
    $("overrides").replaceChildren();
    for (const pattern of config.custom_patterns ?? []) addPattern(pattern);
    for (const [rule, level] of Object.entries(config.severity_overrides ?? {})) addOverride(rule, level);
    show(false);
    if (problem) {
      $("savebar").hidden = false;
      status(sentence(problem), true);
    }
    showAccepted(accepted);
    await loadBackups();
  } catch (error) {
    $("settings-body").hidden = true;
    $("settings-for").textContent = error.message;
  }
}

async function save(event) {
  event.preventDefault();
  const button = $("save");
  button.disabled = true;
  try {
    const { custom_phrases: phrases, ...changes } = collect(); // the page for phrases may have saved others since
    await api("save", { path: project.root, changes });
    project.saved = { ...changes, ...(phrases && { custom_phrases: phrases }) };
    show(false);
    showApplied();
  } catch (error) {
    status(error.message, true);
  } finally {
    button.disabled = false;
  }
}

const empty = (text) => h("li", { className: "note" }, h("span", {}, text));

async function loadBackups() {
  const { backups } = await ask("backups", { path: project.root });
  $("backups").replaceChildren(...(backups.length ? backups.map(({ id, created, moved, edited }) => h("li", {},
    h("span", {}, new Date(created).toLocaleString("en", { dateStyle: "medium", timeStyle: "short" }), h("small", {}, `${plural(moved, "item")} moved, ${plural(edited, "file")} edited`)),
    h("button", { type: "button", onclick: () => { location.hash = "scan"; restore(project.root, id); } }, "Restore"))) : [empty("There are none yet.")]));
}

function showAccepted(lines) {
  $("accepted").replaceChildren(...(lines.length ? lines.map((line) => {
    const item = h("li", {}, h("code", {}, line), iconButton("close", "Show it again", async () => {
      try {
        await api("forget", { path: project.root, lines: [line] });
        showAccepted(lines.filter((other) => other !== line));
      } catch (error) {
        complain(error);
      }
    }));
    return item;
  }) : [empty("There are none.")]));
}

export function startSettings() {
  toolMenu($("set-tools-menu"), $("set-tools"), project.tools, changed);
  $("rule-ids").replaceChildren(...info.rules.map((value) => h("option", { value })));
  form.addEventListener("input", changed);
  form.addEventListener("submit", save);
  $("reload").addEventListener("click", () => loadSettings(true));
  $("add-pattern").addEventListener("click", () => { addPattern().querySelector("input").focus(); changed(); });
  $("add-override").addEventListener("click", () => { addOverride().querySelector("input").focus(); changed(); });
  $("config-preview").previousElementSibling.append(copyButton("Copy", () => `${$("config-preview").textContent}\n`));
  addEventListener("beforeunload", (event) => project.changed && event.preventDefault());
}
