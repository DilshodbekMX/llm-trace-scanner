// Editing a file by hand: its text with the traces marked, what was changed in it, and saving it.

import { $, amount, complain, h, icon, keyOf, notice, pathParts, plural, sentence } from "./dom.js";
import { ask } from "./api.js";
import { codeLines } from "./detail.js";
import { area, caret, field, fillField, goTo, insert, onField, placeOf, refit } from "./field.js";
import { closeFind, isFinding, openFind, search, showCount } from "./find.js";
import { scanAgain } from "./scan.js";
import { filter, scan } from "./state.js";
import { askedFor, dismiss, work } from "./work.js";

const PAUSE = 400; // ms without a key until the text is checked

const dialog = $("editor");
let file = null; // the one that is open

/** Open the file of a result at the place it is about. This ends when the file is closed. */
export async function edit(index) {
  if (scan.running) return complain(new Error("You can edit when the scan is over."));
  const { path, line, column, confidence } = scan.findings[index];
  const opened = await ask("edit", { scan: scan.id, path }).catch(complain);
  if (!opened || dialog.open) return;
  const { text, marks, more, version, encoding, line_ends: ends, lock } = opened;
  // Names that prove nothing are only marked when the list shows them too.
  const shown = (mark) => !mark.confidence || mark.confidence === confidence || filter.sure.has(mark.confidence);
  file = { scan: scan.id, root: scan.root, path, version, saved: text, shown, more, lock, unlocked: false, marked: false, problem: null, backups: [] };
  fillField(text, marks.filter(shown));
  area.ariaLabel = `Text of ${path}`;
  $("editor-path").replaceChildren(...pathParts(path));
  $("editor-format").textContent = [lock && "read-only", encoding, ends].filter(Boolean).join(", ");
  $("editor-changes").replaceChildren();
  $("find").hidden = true;
  showPart("text");
  dialog.showModal();
  refit();
  const at = placeOf(line ?? 1, column ?? 1);
  const { start, end } = field.marks.find((mark) => mark.start >= at) ?? field.marks[0] ?? { start: at };
  goTo(start, end);
  showState();
  await new Promise((closed) => dialog.addEventListener("close", closed, { once: true }));
}

/** Change a text that is read out when it changes, so not when it stays the same. */
function say(id, ...content) {
  const text = h("span", {}, ...content);
  if ($(id).textContent !== text.textContent) $(id).replaceChildren(...text.childNodes);
}

/* The traces in the text */

function traceHere() {
  const at = area.selectionStart; // asked for once, because it takes long in a large file
  return field.marks.findIndex((mark) => mark.start <= at && at < mark.end);
}

function showPlace() {
  const { marks } = field, { line, column } = caret(), here = traceHere();
  const total = file.more ? `more than ${amount(marks.length)}` : amount(marks.length);
  const { what, confidence, cut } = marks[here] ?? {};
  $("editor-position").textContent = `Line ${amount(line)}, column ${amount(column)}`;
  say("editor-place", ...(!marks.length ? [file.marked ? "No traces left in the text" : "No traces in the text"]
    : here < 0 ? [h("b", {}, total), marks.length === 1 ? " place is marked" : " places are marked"]
    : [h("b", {}, `${amount(here + 1)} of ${total}`), h("span", {}, what ? `${what}${confidence === "high" ? "" : `, ${confidence} confidence`}` : "The word that the file name has too")]));
  $("editor-before").disabled = $("editor-next").disabled = !marks.length;
  $("editor-cut").hidden = !cut;
  file.marked ||= marks.length > 0;
  if (isFinding()) showCount();
}

/** Go to the next place that is marked, or back with -1. After the last one comes the first. */
function step(by) {
  const { marks } = field, at = area.selectionStart;
  if (!marks.length) return;
  const next = by > 0 ? marks.findIndex((mark) => mark.start > at) : marks.findLastIndex((mark) => mark.start < at);
  const { start, end } = marks.at(next < 0 && by > 0 ? 0 : next);
  showPart("text");
  goTo(start, end);
}

/** Take out the trace that the caret is in, and with it the comment or line that is there for nothing else. */
async function cut() {
  const mine = file, { text } = field, trace = field.marks[traceHere()];
  if (!trace?.cut) return;
  const part = await ask("cut", { scan: mine.scan, path: mine.path, text, start: trace.start }).catch((error) => { if (file === mine) complain(error); });
  if (!part || file !== mine || field.text !== text) return;
  area.focus({ preventScroll: true });
  insert(part.text, part.start, part.end);
  checkSoon(0);
}

/** Where the marks are after a change. Those that the change touches are gone until the text is checked. */
function shifted(marks, { at, removed, added }) {
  const by = added.length - removed.length;
  return marks.flatMap((mark) => (mark.end <= at ? [mark] : mark.start >= at + removed.length ? [{ ...mark, start: mark.start + by, end: mark.end + by }] : []));
}

/* What is in the text now, and how it differs from the file */

const comparing = () => dialog.dataset.part === "changes";

function checkSoon(pause = PAUSE) {
  clearTimeout(file.timer);
  file.timer = setTimeout(check, pause);
}

async function check() {
  const mine = file, { text } = field, diff = comparing();
  if (mine.checking) return; // the next one starts when this one is done
  mine.checking = true;
  const found = await ask("check", { scan: mine.scan, path: mine.path, text, version: mine.version, diff }).catch((error) => { if (file === mine) complain(error); });
  mine.checking = false;
  if (file !== mine) return;
  if (field.text !== text || comparing() !== diff) return checkSoon(0);
  if (!found) return;
  Object.assign(mine, { more: found.more, problem: found.problem });
  field.marks = found.marks.filter(mine.shown);
  if (diff) showChanges(found);
  refit();
  showState();
}

function showChanges({ diff, more_lines: more }) {
  $("editor-changes").replaceChildren(diff.length
    ? h("div", { className: "code" }, codeLines(diff), more ? h("div", { className: "note" }, h("span", {}, `and ${plural(more, "more line")}`)) : null)
    : h("p", { className: "note" }, "Nothing is changed. The text is the same as in the file."));
}

/** Show the text or what was changed in it. */
function showPart(part) {
  if (dialog.dataset.part === part) return;
  dialog.dataset.part = part;
  for (const input of $("editor-part").querySelectorAll("input")) input.checked = input.value === part;
  if (part === "changes") checkSoon(0);
}

function showState() {
  const { saved, saving, backups, problem } = file, changed = field.text !== saved;
  $("editor-save").disabled = !changed || saving;
  say("editor-saved", saving ? "Saving" : changed ? "Not saved yet" : backups.length ? "Saved, the original is in the backup" : "");
  $("editor-problem").hidden = !problem;
  if (problem) $("editor-problem").replaceChildren(icon("alert"), h("span", {}, `Line ${amount(problem.line)}: ${problem.text}`));
}

function goToProblem({ line, column }) {
  showPart("text");
  goTo(placeOf(line, column));
}

/* Saving and closing */

const clearNotices = () => dialog.querySelector(".notices").replaceChildren();

/** Save the text. True when the file has it. */
async function save(anyway = false) {
  const mine = file, { text } = field;
  if (mine.saving || text === mine.saved) return text === mine.saved;
  mine.saving = true;
  showState();
  if (mine.lock && !mine.lock.own && (anyway || mine.unlocked)) notice(askedFor());
  try {
    const { problems, backup, version } = await ask("write", { scan: mine.scan, path: mine.path, text, version: mine.version, anyway, unlocked: mine.unlocked });
    if (problems) {
      const at = problems.find((problem) => problem.line);
      notice(problems.map((problem) => sentence(at === problem ? `Line ${amount(at.line)}: ${at.text}` : problem.text)).join(" "), { bad: true, actions: [
        at && { label: "Show the place", run: () => { clearNotices(); goToProblem(at); } },
        { label: "Save anyway", run: () => save(true) },
      ].filter(Boolean) });
      return false;
    }
    clearNotices();
    Object.assign(mine, { saved: text, version, unlocked: true });
    if (backup) mine.backups.push(backup);
    await scanAgain([mine.path]);
    if (comparing()) checkSoon(0);
    return true;
  } catch (error) {
    complain(error);
    return false;
  } finally {
    mine.saving = false;
    if (file === mine) showState();
  }
}

let question = null;

/** Close the file, but not before asking when it has changes that are not saved. */
function leave() {
  if (field.text === file.saved) return dialog.close();
  if (question?.isConnected) {
    clearNotices();
    return area.focus({ preventScroll: true });
  }
  question = notice("Your changes are not saved.", { bad: true, actions: [
    { label: "Discard them", run: () => dialog.close() },
    { label: "Save and close", run: async () => { if (await save()) dialog.close(); } },
  ] });
  question.querySelector("button:nth-of-type(2)").focus();
}

async function undo({ scan: id, root, path, backups }) {
  try {
    for (const backup of backups.reverse()) {
      const { kept, stopped } = await work("restore", { path: root, backup }, { heading: "Undoing the changes", unit: "put back" });
      if (stopped || kept.length) throw new Error(`${path} was not put back${stopped ? "" : `: ${kept[0][1]}`}. The original is in the backup, which you can restore under Settings.`);
    }
    if (scan.id === id) await scanAgain([path]);
    notice(`${path} is as it was before.`);
  } catch (error) {
    complain(error);
  } finally {
    dismiss();
  }
}

function onClosed() {
  const closed = file;
  clearTimeout(closed.timer);
  file = null;
  fillField("", []);
  clearNotices();
  if (closed.backups.length) notice(`Saved ${closed.path}.`, { actions: [{ label: "Undo", run: () => undo(closed) }] });
}

function onKey(event) {
  if (!file || event.isComposing) return;
  const command = (event.ctrlKey || event.metaKey) && !event.altKey, key = keyOf(event);
  const run = key === "escape" ? (isFinding() ? closeFind : leave)
    : key === "f8" ? () => step(event.shiftKey ? -1 : 1)
    : !command ? null
    : key === "s" ? () => save()
    : key === "." ? cut
    : key === "f" || key === "h" ? () => { showPart("text"); openFind(); }
    : null;
  if (!run) return;
  event.preventDefault();
  run();
}

onField({
  typed(change) {
    field.marks = shifted(field.marks, change);
    search();
    showState();
    checkSoon();
  },
  moved: () => file && showPlace(),
});
dialog.addEventListener("close", onClosed);
dialog.addEventListener("cancel", (event) => event.preventDefault()); // the key is dealt with below
document.addEventListener("keydown", onKey); // not on the dialog, because a click next to its buttons takes the focus out of it
addEventListener("beforeunload", (event) => { if (file && field.text !== file.saved) event.preventDefault(); });

$("editor-part").addEventListener("change", (event) => showPart(event.target.value));
$("editor-find").addEventListener("click", () => { showPart("text"); openFind(); });
$("editor-before").addEventListener("click", () => step(-1));
$("editor-next").addEventListener("click", () => step(1));
$("editor-cut").addEventListener("click", cut);
$("editor-problem").addEventListener("click", () => goToProblem(file.problem));
$("editor-save").addEventListener("click", () => save());
$("editor-close").addEventListener("click", leave);
