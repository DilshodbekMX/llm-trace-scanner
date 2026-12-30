// Replacing words in many files at once, after a look at what would change.

import { $, amount, complain, h, icon, notice, plural, sentence, split } from "./dom.js";
import { api, ask } from "./api.js";
import { codeLines } from "./detail.js";
import { filePaths, openFinding } from "./results.js";
import { editedFile, fileList, lookAgain, part, reasons, restore } from "./review.js";
import { messages } from "./scan.js";
import { filter, scan } from "./state.js";

const PAUSE = 400; // ms without a key until the files are looked through
const OPEN = 10; // files whose changes are shown at once

const dialog = $("replace"), words = $("replace-words"), by = $("replace-by"), exact = $("replace-exact"), where = $("replace-where"), go = $("replace-go");
let files = []; // those with the words, and what would change in them
let ticks = new Map(); // what the user has ticked or unticked
let known = null; // which files have the words, so that they are looked for only once
let looking = null; // the way to stop the search that is under way
let timer;

export function openReplace() {
  const { match, highlight } = openFinding() ?? {};
  const all = filePaths(false).length, listed = filePaths(true).length;
  words.value = (match && split(match, highlight ?? [0, Infinity])[1].trim()) || $("search").value.trim() || words.value; // without the sign of the comment
  where.replaceChildren(h("option", { value: "all" }, `All ${plural(all, "file")} with results`), h("option", { value: "list" }, `The ${plural(listed, "file")} that ${listed === 1 ? "matches" : "match"} the filters`));
  where.value = filter.text || filter.tool || filter.folder || filter.types.size || filter.phrase ? "list" : "all";
  where.parentElement.hidden = all === listed;
  [files, ticks, known] = [[], new Map(), null];
  dialog.showModal();
  look();
  (words.value ? by : words).focus();
}

const request = (paths) => ({ scan: scan.id, paths, words: words.value, by: by.value, exact: exact.checked });

/** Send one request to look for the words, and tell how far it is. */
async function search(paths, signal, progress = () => {}) {
  const response = await api("find", request(paths), signal);
  for await (const message of messages(response.body)) {
    if (message.type === "progress") progress(message.done);
    else if (message.type === "error") throw new Error(sentence(message.message));
    else if (message.type === "done") return message;
  }
  throw new Error("The search was cut off. Look in the terminal to see whether the scanner is still running.");
}

async function look() {
  clearTimeout(timer);
  looking?.abort();
  const control = looking = new AbortController(), key = JSON.stringify([words.value, exact.checked, where.value]);
  const paths = known?.key === key ? known.paths : filePaths(where.value === "list");
  go.disabled = true;
  try {
    const found = !words.value ? { files: [], kept: [], same: [] }
      : await search(paths, control.signal, (done) => { $("replace-note").textContent = `Looked in ${amount(done)} of ${plural(paths.length, "file")}`; });
    if (looking !== control) return;
    looking = null;
    files = found.files;
    known = { key, paths: [...files.map(({ path }) => path), ...found.kept.map(([path]) => path), ...found.same] };
    showFiles(found.kept, found.same.length);
  } catch (error) {
    if (control.signal.aborted) return;
    looking = null;
    complain(error);
  }
}

function lookSoon() {
  go.disabled = true;
  clearTimeout(timer);
  timer = setTimeout(look, PAUSE);
}

/* What was found */

const isTicked = ({ path, caution }) => ticks.get(path) ?? !caution;

function tick(some, wanted) {
  for (const { path } of some) ticks.set(path, wanted);
  for (const box of $("replace-files").querySelectorAll("input[data-path]")) box.checked = isTicked(files[box.dataset.path]);
  showCounts();
}

function showFiles(kept, same) {
  $("replace-files").replaceChildren(...[
    files.length > 1 && h("label", { className: "every" }, h("input", { type: "checkbox", id: "replace-all", onchange: (event) => tick(files, event.target.checked) }), h("span", { id: "replace-ticked" })),
    ...files.map((file, i) => h("div", { className: "choice" },
      h("input", { type: "checkbox", "data-path": i, checked: isTicked(file), ariaLabel: `Change ${file.path}`, onchange: (event) => tick([file], event.target.checked) }),
      changesOf(file, i < OPEN))),
    part("see", "Left alone", kept.length, fileList(kept.map(([path, reason]) => [path, sentence(reason)]))),
    !files.length && !kept.length && h("p", { className: "note" }, !words.value ? "Type the words to look for."
      : same ? `Nothing would change. ${plural(same, "file has", "files have")} these words already.` : "None of these files has these words."),
  ].filter(Boolean));
  showCounts();
}

function changesOf(file, open) {
  const caution = file.caution && h("span", { className: "caution" }, icon("alert"), sentence(file.caution));
  const node = editedFile({ ...file, more: file.more ?? 0 }, open && file.more !== null, "place", caution);
  if (file.more === null) { // there were too many files to send the changes of all
    node.addEventListener("toggle", async () => {
      const { files: [now] } = await search([file.path]).catch((error) => { complain(error); return { files: [] }; });
      if (now) node.querySelector(".code").replaceChildren(...codeLines(now.diff));
    }, { once: true });
  }
  return node;
}

function showCounts() {
  const chosen = files.filter(isTicked), places = chosen.reduce((sum, { count }) => sum + count, 0);
  if ($("replace-all")) {
    $("replace-all").checked = chosen.length > 0;
    $("replace-all").indeterminate = chosen.length > 0 && chosen.length < files.length;
    $("replace-ticked").textContent = `${amount(chosen.length)} of ${plural(files.length, "file")} ticked`;
  }
  $("replace-note").textContent = files.length ? "Originals are kept in .llmscan-backup, so this can be undone." : "";
  go.textContent = `${by.value ? "Replace" : "Remove"} ${places ? plural(places, "place") : ""}`;
  go.disabled = !places || looking !== null;
}

async function replace() {
  go.disabled = true;
  go.textContent = by.value ? "Replacing" : "Removing";
  try {
    const { root, backup, edited, count, kept } = await ask("replace", request(files.filter(isTicked).map(({ path }) => path)));
    await lookAgain(edited);
    dialog.close();
    notice(edited.length ? `${by.value ? "Replaced" : "Removed"} ${plural(count, "place")} in ${plural(edited.length, "file")}.${kept.length ? ` ${plural(kept.length, "file")} left alone:` : ""}` : "Nothing was changed:", {
      bad: !edited.length, list: reasons(kept), actions: backup ? [{ label: "Undo", run: () => restore(root, backup) }] : [],
    });
  } catch (error) {
    complain(error);
    showCounts();
  }
}

dialog.addEventListener("close", () => {
  looking?.abort();
  looking = null;
  clearTimeout(timer);
  $("replace-files").replaceChildren();
  dialog.querySelector(".notices").replaceChildren();
});
$("replace-form").addEventListener("submit", (event) => { event.preventDefault(); look(); });
$("replace-form").addEventListener("input", lookSoon);
go.addEventListener("click", replace);
for (const id of ["replace-close", "replace-cancel"]) $(id).addEventListener("click", () => dialog.close());
