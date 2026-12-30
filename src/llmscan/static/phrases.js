// The phrases to look for: those of the user, which are in the settings of the project, and those the scanner knows.

import { $, amount, h, icon, iconButton, notice, plainButton, plural, quiet, sentence } from "./dom.js";
import { api, ask } from "./api.js";
import { chosenPath, scannedAt, showApplied } from "./form.js";
import { NO_FILTERS } from "./results.js";
import { follow, openFolder, startScan, takeFindings } from "./scan.js";
import { info, knownTools, scan, setFilter } from "./state.js";

const NAME = "NAME"; // stands for a tool in the phrases that the scanner knows
const own = { root: "", phrases: [], editing: null };
const look = { wanted: 0, running: false, some: false, ended: Promise.resolve(), stopped: false };

const quoted = (words) => `\u201c${words}\u201d`;
const isScanned = () => scan.root !== "" && scan.root === own.root;

/* The phrases of the user */

export async function loadPhrases() {
  showKnown();
  const path = chosenPath();
  $("phrases-own").hidden = !path;
  if (!path) {
    $("phrases-for").textContent = "Your own phrases belong to a project. Choose its folder on the Scan page to add some.";
    return;
  }
  try {
    const { root, problem, phrases } = await ask("config", { path });
    if (path !== chosenPath()) return;
    Object.assign(own, { root, phrases, editing: null });
    $("phrases-for").replaceChildren("Words to look for in ", h("code", {}, root), ", besides those the scanner knows. When you clean, they are replaced with what you enter here, or removed.");
    $("phrases-own").hidden = Boolean(problem);
    if (problem) notice(sentence(problem), { bad: true, actions: [{ label: "Settings", run: () => { location.hash = "settings"; } }] });
    show();
  } catch (error) {
    $("phrases-own").hidden = true;
    $("phrases-for").textContent = error.message;
  }
}

/** Save the list and look for what is new in it. False when the scanner does not accept it. */
async function save(phrases) {
  const list = phrases.map(({ find, replace, match_case: exact }) => ({ find, ...(replace && { replace }), ...(exact && { match_case: true }) }));
  try {
    const { phrases: saved } = await ask("save", { path: own.root, changes: { custom_phrases: list } });
    Object.assign(own, { phrases: saved, editing: null });
  } catch (error) {
    notice(error.message, { bad: true });
    return false;
  }
  quiet();
  show();
  showApplied();
  lookAround();
  return true;
}

/** The two fields and the switch for a phrase, in the form for a new one and in the row of one that is changed. */
const typed = (form) => {
  const { find, replace, match_case: exact } = form.elements;
  return { find: find.value.trim(), replace: replace.value.trim(), match_case: exact.checked };
};

async function add(event) {
  event.preventDefault();
  const form = event.target, phrase = typed(form), button = form.querySelector("button");
  if (!phrase.find) return form.elements.find.focus();
  button.disabled = true;
  if (await save([phrase, ...own.phrases])) form.reset();
  button.disabled = false;
  form.elements.find.focus();
}

function remove(index) {
  const before = own.phrases, gone = before[index];
  save(before.toSpliced(index, 1)).then((saved) => saved && notice(`${quoted(gone.find)} is no longer looked for.`, {
    actions: [{ label: "Undo", run: () => save(own.phrases.toSpliced(index, 0, gone)) }],
  }));
}

function edit(index) {
  own.editing = index;
  show();
  if (index !== null) $("phrase-list").querySelector("form input").select();
}

/** Where a phrase was found, also as a part of a longer credit. */
function places({ id }) {
  let all = 0, reported = 0;
  scan.findings.forEach((f, index) => {
    if (scan.hidden.has(index) || (f.id !== id && !f.covers?.includes(id))) return;
    all += f.count;
    if (f.action === "report") reported += f.count;
  });
  return { all, reported };
}

function found(phrase) {
  if (!isScanned() || scan.running || (look.running && !look.some)) return null;
  const { all, reported } = places(phrase);
  if (!all) return h("span", { className: "note" }, look.running ? "None so far" : "Not found");
  return [h("button", { type: "button", className: "plain-button", title: "Show them in the results", onclick: () => {
    setFilter({ ...NO_FILTERS, phrase, picked: false });
    $("search").value = "";
    location.hash = "scan";
  } }, plural(all, "place")), reported ? h("small", { title: "Nothing is changed in program code and in patches, because they could stop working" }, reported === all ? "only reported" : `${amount(reported)} only reported`) : null];
}

const row = (phrase, index) => h("li", {},
  h("p", { className: "find" }, h("mark", {}, phrase.find)),
  icon("arrow"),
  h("p", { className: "by" }, phrase.replace ? h("ins", {}, phrase.replace) : h("span", { className: "note" }, "removed")),
  h("p", { className: "found" }, found(phrase)),
  h("p", { className: "note exact" }, phrase.match_case ? "Match case" : ""),
  h("div", { className: "tools-of" }, iconButton("edit", `Change ${quoted(phrase.find)}`, () => edit(index)), iconButton("close", `Do not look for ${quoted(phrase.find)} any more`, () => remove(index))));

const input = (name, value, label, props) => h("input", { name, value, ariaLabel: label, className: "mono", autocomplete: "off", spellcheck: false, ...props });
const editedRow = (phrase, index) => h("li", { className: "editing" }, h("form", { onsubmit: async (event) => {
  event.preventDefault();
  const changed = typed(event.target);
  if (changed.find) save(own.phrases.with(index, changed));
}, onkeydown: (event) => { if (event.key === "Escape") edit(null); } },
input("find", phrase.find, "Find"), icon("arrow"), input("replace", phrase.replace, "Replace with", { placeholder: "Nothing, only remove it" }),
h("label", { className: "check" }, h("input", { type: "checkbox", name: "match_case", checked: phrase.match_case }), "Match case"),
h("div", { className: "tools-of" }, h("button", { className: "primary" }, "Save"), h("button", { type: "button", onclick: () => edit(null) }, "Cancel"))));

function show() {
  $("phrase-list").replaceChildren(...own.phrases.map((phrase, index) => (index === own.editing ? editedRow : row)(phrase, index)));
  $("phrases-none").hidden = own.phrases.length > 0;
  if (!look.running) showState();
}

/* Looking for them */

function showState() {
  const node = $("look-state");
  $("look").hidden = !own.phrases.length;
  $("look-bar").hidden = $("look-stop").hidden = true;
  if (scan.running && isScanned()) node.replaceChildren("They are looked for as soon as the scan is over.");
  else if (!isScanned() && scannedAt(own.root)) node.replaceChildren("They are looked for in the next scan of this folder. ", plainButton("Look for them now", () => openFolder(own.root, { stay: true }).then(lookAround)));
  else if (!isScanned()) node.replaceChildren("They are looked for in the next scan of this folder. ", plainButton("Scan now", () => startScan()));
  else if (scan.outdated) node.replaceChildren("They have changed since the last scan. ", plainButton("Look for them", lookAround));
  else if (look.stopped) node.replaceChildren("Stopped before the end, so some places may be missing. ", plainButton("Look again", lookAround));
  else node.replaceChildren("They were looked for in all files. ", plainButton("Show the results", () => { location.hash = "scan"; }));
}

function showProgress({ share, with_results: first, files_done: done, files_listed: all, places: count }) {
  $("look-bar").hidden = $("look-stop").hidden = false;
  if (share === null) $("look-bar").removeAttribute("value");
  else $("look-bar").value = share;
  $("look-state").textContent = `${share === null ? `Listing ${plural(all, "file")}` : `Looked in ${amount(done)} of ${plural(all, "file")}${first ? " with results" : ""}`}, ${plural(count, "place")} so far`;
}

/** Look for the phrases in all files of the scanned project. When they change meanwhile, this starts over. */
async function lookAround() {
  const mine = ++look.wanted;
  if (look.running) await api("stop", { scan: scan.id }).catch(() => {});
  await look.ended;
  await scan.ended;
  if (mine !== look.wanted || !isScanned() || scan.running) return show();
  look.ended = run();
}

/** Look for what has changed since the last scan. */
export async function lookNow() {
  await loadPhrases();
  await lookAround();
}

async function run() {
  const { id } = scan, isMine = () => scan.id === id; // the page may go on to another folder meanwhile
  Object.assign(look, { running: true, some: false, stopped: false });
  show();
  showProgress({ share: null, files_done: 0, files_listed: 0, places: 0 });
  try {
    const result = await follow("look", { scan: id }, (message) => {
      if (!isMine()) return;
      if (message.type === "progress") return showProgress(message);
      takeFindings(message); // from the files that had results, and the other files come now
      look.some = true;
      show();
    });
    if (isMine()) {
      look.stopped = result.stopped;
      scan.outdated = false;
      takeFindings(result);
      for (const what of result.too_many) notice(`${what} is in more than 10,000 places, and the others are not in the results. Longer phrases are found in fewer places.`, { bad: true });
    }
  } catch (error) {
    look.stopped = isMine();
    if (isMine()) notice(error.message, { bad: true });
  }
  look.running = false;
  show();
}

/* The phrases the scanner knows */

function showKnown() {
  const wanted = knownTools().reduce((text, { label }) => text.replaceAll(label.toLowerCase(), NAME.toLowerCase()), $("known-phrase").value.trim().toLowerCase());
  const filled = (text) => text.replaceAll("{}", NAME);
  const groups = info.phrases.map((group) => ({ ...group, sentences: group.sentences.filter((text) => filled(text).toLowerCase().includes(wanted)) })).filter(({ sentences }) => sentences.length);
  $("phrases-known").hidden = false;
  $("known-phrases").hidden = !groups.length;
  $("known-none").hidden = groups.length > 0;
  $("known-phrases").replaceChildren(...groups.map(({ title, cleaning, sentences }) => h("section", {},
    h("div", {}, h("h3", {}, title), h("p", { className: "note" }, `${plural(sentences.length, "phrase")}, ${cleaning.toLowerCase()}`)),
    h("ul", { className: "wordings mono" }, sentences.map((text) => h("li", {}, text.split("{}").flatMap((part, i) => (i ? [h("i", {}, NAME), part] : [part]))))))));
}

$("known-phrases-title").textContent = `${info.phrases.reduce((sum, { sentences }) => sum + sentences.length, 0)} phrases it knows already`;
$("known-phrases-note").textContent = `You do not have to add these. ${NAME} stands for any AI tool or model in the list under About. When a sentence also says other things, only the name is cut out of it, and only if you tick it.`;
$("phrase-form").addEventListener("submit", add);
$("known-phrase").addEventListener("input", showKnown);
$("look-stop").addEventListener("click", (event) => {
  event.target.disabled = true;
  api("stop", { scan: scan.id }).catch((error) => notice(error.message, { bad: true })).finally(() => { event.target.disabled = false; });
});
