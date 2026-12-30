// What happens to the results: review, clean, undo and export.

import { $, amount, complain, fill, h, icon, iconButton, nameOf, notice, pathParts, plural, quiet, sentence } from "./dom.js";
import { api, ask } from "./api.js";
import { codeLines } from "./detail.js";
import { choose, chosen, renderCounts } from "./results.js";
import { follow, openFolder, startScan, stopScan, takeFiles } from "./scan.js";
import { info, scan, waits } from "./state.js";
import { wordTable } from "./words.js";
import { conclude, dismiss, work } from "./work.js";

const PAUSE = 500; // ms without a key until the changes are worked out again

const dialog = $("dialog");
const close = () => dialog.close();
const typed = { put: {}, root: "" }; // what the user wants in the place of words that are only reported, also when the review is opened again

export function part(sign, title, count, ...content) {
  return count ? h("section", {}, h("h3", {}, icon(sign), title, h("b", {}, amount(count))), content) : null;
}

export const fileList = (items) => h("ul", {}, items.map(([path, note]) => h("li", {}, h("code", { className: "path" }, pathParts(path)), note ? h("span", { className: "note" }, note) : null)));

/** What changes in a file. When that was not sent, because there are too many files, it is fetched as soon as the user wants to see it. */
export function editedFile({ path, count, diff, more }, open, { unit = "trace", remark = null, later = null } = {}) {
  const code = h("div", { className: "code" });
  const show = (lines, left) => code.replaceChildren(...codeLines(lines), ...(left ? [h("div", { className: "note" }, h("span", {}, `and ${plural(left, "more line")}`))] : []));
  const load = () => later().then((now) => now && show(now.diff, now.more), complain);
  const node = h("details", { open },
    h("summary", {}, icon("right"), h("code", { className: "path" }, pathParts(path)), remark, h("span", { className: "note" }, plural(count, unit))), code);
  if (more !== null) show(diff, more);
  else if (open) load();
  else node.addEventListener("toggle", load, { once: true });
  return node;
}

/* What is held back, and what the user can allow */

/** The names of all who own something, such as "root" or "root and ann". */
const ownersOf = (items) => [...new Set(items.map(({ lock }) => lock.owner))].join(" and ");
/** Why something was held back, for as long as the user looks at it. */
const heldNote = ({ why = {}, lock }) => [why.needed && h("span", { className: "caution", title: sentence(why.needed) }, icon("alert"), "may be needed"),
  why.pinned && h("span", { className: "caution" }, icon("alert"), "checksum recorded"),
  lock && h("span", { className: "caution" }, icon("lock"), lock.own ? "read-only" : `belongs to ${lock.owner}`)].filter(Boolean);

/** What stays in a file that is changed apart from that. */
const namesNote = ({ names }) => names > 0 && h("span", { className: "caution", title: "They are names that a program works with, or a part of a link or a path, so they are not changed." }, icon("see"), names === 1 ? "1 name in code or links stays" : `${amount(names)} names in code or links stay`);

const ALLOW = {
  needed: {
    label: "Also change programs, papers and patches",
    note: (items, on) => (on ? "Look at these changes before you clean, because a program can do something else after them, and a patch may not apply any more."
      : `${plural(items.length, "file")} left alone, because ${items.length === 1 ? "it" : "they"} may need the words that are only reported.`),
  },
  pinned: {
    label: "Also change files whose checksum is recorded",
    note: (items, on) => (on ? "Checks against those checksums will fail after this." : `${plural(items.length, "file")} left alone, because a check against the recorded checksum would fail after the change.`),
  },
  locked: {
    label: "Also change what you can only read",
    note(items, on) {
      const foreign = items.filter(({ lock }) => !lock.own), owners = ownersOf(foreign), all = foreign.length === items.length;
      const who = all ? (items.length === 1 ? `It belongs to ${owners}` : `They belong to ${owners}`) : `${amount(foreign.length)} of them ${foreign.length === 1 ? "belongs" : "belong"} to ${owners}`;
      return [
        on ? !all && "What is yours is made writable for the change, and is read-only again after it." : `${plural(items.length, "file")} left alone, because you may only read ${items.length === 1 ? "it" : "them"}.`,
        foreign.length > 0 && (info.asks ? `${who}, so the system will ask for your password. The scanner does not get to see it.`
          : `${who}, and there is no way to ask for your password here. Start the scanner in a terminal to change ${foreign.length === 1 ? "it" : "them"} too.`),
      ].filter(Boolean).join(" ");
    },
  },
};

/** Show what cleaning would do, before anything is changed. */
export async function review() {
  const selected = chosen(), button = $("review");
  if (typed.root !== scan.root) Object.assign(typed, { put: {}, root: scan.root });
  button.disabled = true;
  button.textContent = "Preparing the review";
  let plan;
  try {
    plan = await work("preview", { scan: scan.id, selected, put: typed.put }, { heading: "Preparing the review", unit: "checked" });
  } catch (error) {
    return complain(error);
  } finally {
    renderCounts();
  }
  dismiss();
  if (!plan.stopped) showReview(plan, selected);
}

function showReview(plan, selected) {
  const allowed = new Set(), boxes = new Map(), nodes = new Map(); // what the user has opened stays open
  const note = h("p"), body = h("div", { className: "changes" });
  const go = h("button", { type: "button", className: "primary", onclick: () => clean(selected, [...allowed], go) }, "Clean");
  const unsure = !plan.all_lists && h("p", { className: "wide" }, "The project is too large to look for recorded checksums in all of it, so these changes may break one.");

  /** What the user can allow, if there is something that is held back for this reason. */
  function boxFor(reason) {
    const { label, note: say } = ALLOW[reason], items = plan.held.filter(({ why }) => reason in why);
    if (!items.length) return null;
    if (reason === "locked" && !info.asks && !items.some(({ lock }) => lock.own)) return h("p", { className: "wide" }, say(items, false));
    if (!boxes.has(reason)) {
      const text = h("small");
      boxes.set(reason, { text, node: h("label", { className: "allow wide" }, h("input", { type: "checkbox", onchange: ({ target }) => {
        if (target.checked) allowed.add(reason);
        else allowed.delete(reason);
        show();
      } }), h("span", {}, label, text)) });
    }
    const { text, node } = boxes.get(reason);
    text.textContent = say(items, allowed.has(reason));
    return node;
  }
  function nodeOf(edit, open) {
    const before = nodes.get(edit.path);
    if (before?.edit === edit) return before.node;
    const node = editedFile(edit, before ? before.node.open : open, { remark: [...heldNote(edit), namesNote(edit)], later: () => ask("change", { scan: scan.id, path: edit.path }) });
    nodes.set(edit.path, { edit, node });
    return node;
  }
  const isFree = ({ why, lock }) => Object.keys(why).every((reason) => allowed.has(reason)) && (!lock || lock.own || info.asks);

  function show() {
    const { moves, edits, kept, held } = plan, given = Object.keys(ALLOW).map(boxFor).filter(Boolean);
    const free = held.filter(isFree), more = (kind) => free.filter((one) => ("diff" in one) === (kind === "edit"));
    const moved = [...more("move"), ...moves], edited = [...more("edit"), ...edits], total = moved.length + edited.length;
    const reasons = new Map(held.map(({ path, why }) => [path, Object.entries(why).find(([reason]) => !allowed.has(reason))?.[1]]));
    const released = new Set(free.map(({ path }) => path)), left = kept.filter(([path]) => !released.has(path));
    const side = [
      part("backup", "Moved to the backup", moved.length, h("ul", {}, moved.map((one) => h("li", {}, h("code", { className: "path" }, pathParts(one.path)), heldNote(one),
        one.path.endsWith("/") && h("span", { className: "note" }, plural(one.files, "file")))))),
      part("see", "Left alone", left.length, fileList(left.map(([path, reason]) => [path, sentence(reasons.get(path) ?? reason)]))),
    ].filter(Boolean);
    const diffs = part("erase", "Edited", edited.length, edited.map((edit, i) => nodeOf(edit, i < 20)));
    const at = body.scrollTop;
    dialog.classList.toggle("narrow", !words && (!side.length || !diffs));
    fill(body, [words, ...given, total > 0 && unsure, side.length > 0 && h("div", { className: diffs ? "" : "wide" }, side), diffs && h("div", { className: side.length ? "" : "wide" }, diffs)].filter(Boolean));
    body.scrollTop = at;
    note.textContent = total ? "Originals are kept in .llmscan-backup, so this can be undone."
      : given.length ? "Nothing is cleaned unless you allow it above." : left.length ? "None of these can be cleaned." : "Nothing would change.";
    go.disabled = !total;
  }

  let timer, looking = null; // when to work out the changes again, and how to stop that
  const wait = () => {
    clearTimeout(timer);
    looking?.abort();
    go.disabled = true;
    dialog.classList.add("stale");
    note.textContent = "Working out the changes";
  };
  async function again() {
    wait();
    const mine = looking = new AbortController();
    try {
      const now = await follow("preview", { scan: scan.id, selected, put: typed.put }, ({ share }) => { if (share) note.textContent = `Working out the changes, ${Math.floor(share * 100)}%`; }, mine.signal);
      if (looking === mine) plan = now;
    } catch (error) {
      if (mine.signal.aborted) return;
      complain(error);
    }
    if (looking !== mine) return;
    looking = null;
    dialog.classList.remove("stale");
    show();
  }
  const words = plan.words.length > 0 && wordTable(plan.words, typed.put, () => { wait(); timer = setTimeout(again, PAUSE); });
  if (words) words.addEventListener("keydown", (event) => { if (event.key === "Enter") again(); });

  show();
  dialog.classList.remove("stale");
  dialog.replaceChildren(
    h("header", {}, h("h2", { id: "dialog-title" }, "Review the changes"), iconButton("close", "Close", close)),
    h("div", { className: "notices", role: "status" }), body,
    h("footer", {}, note, h("button", { type: "button", onclick: close }, "Cancel"), go));
  dialog.addEventListener("close", () => { clearTimeout(timer); looking?.abort(); }, { once: true });
  dialog.showModal();
  (words ? words.querySelector("li:not(.same) input.mono") : go.disabled ? dialog.querySelector("footer button") : go).focus();
}

/* Doing it */

const MANY = 50; // lines in a message
const reasons = (kept) => [...kept.slice(0, MANY).map(([path, reason]) => `${path}: ${reason}`), ...(kept.length > MANY ? [`and ${amount(kept.length - MANY)} more`] : [])];

/** What was left alone, for the end of some work. */
const leftAlone = (kept, heading = "Left alone") => part("see", heading, kept.length, fileList(kept.map(([path, reason]) => [path, sentence(reason)])));

/** The scanner does not know the results any more, or something went wrong in the middle. Start from what is in the files now. */
const startOver = () => (info.recent ? openFolder(scan.root, { keepNotice: true, again: true }) : startScan({ keepNotice: true }));

/** Some files have changed. Show what is left in them, in the results and in a few words. */
export function tell(result, { did, unit, heading, lines }) {
  const { root = scan.root, backup, moved, edited, kept, stopped, found } = result, any = moved.length + edited.length > 0;
  if (found) takeFiles([...moved, ...edited], result);
  const undo = backup && any ? [{ label: "Undo", run: () => restore(root, backup) }] : [];
  notice(!any && !stopped ? "Nothing was changed:" : `${stopped ? "Stopped. " : ""}${did}${kept.length ? ` ${plural(kept.length, "item")} left alone:` : ""}`, { bad: !any, list: reasons(kept), actions: undo });
  conclude({ heading: stopped ? "Stopped" : any ? heading : "Nothing was changed", unit, lines, stopped, more: leftAlone(kept), actions: undo,
    note: `${undo.length ? "The originals are in the backup. You can undo this here, or later under Settings." : ""}${stopped ? " To go on, start again with the rest." : ""}`.trim() });
}

/** What is only reported and still there in a file that is done stays there, because the user wants that or because it cannot change. */
function untickRest(files, { edited, kept, stopped }) {
  const done = new Set(edited), left = new Set(kept.map(([path]) => path));
  const isDone = (path) => done.has(path) || (!stopped && files.has(path) && !left.has(path));
  choose(scan.findings.flatMap((finding, index) => (waits(finding) && !scan.kept.has(index) && isDone(finding.path) ? [index] : [])), false);
}

async function clean(selected, insist, button) {
  const files = new Set(selected.map((index) => scan.findings[index].path));
  button.disabled = true;
  button.textContent = "Cleaning";
  try {
    const result = await work("clean", { scan: scan.id, selected, insist, put: typed.put }, { heading: `Cleaning ${nameOf(scan.root)}`, unit: "cleaned", kind: "clean" });
    const { moved, edited, kept, stopped, backup } = result;
    if (stopped && !backup) return dismiss(); // nothing was changed yet, so this is the review again
    cleaning = true;
    close();
    const done = [moved.length && `${plural(moved.length, "item")} moved`, edited.length && `${plural(edited.length, "file")} edited`].filter(Boolean);
    tell(result, { did: done.length ? `Cleaned: ${done.join(", ")}.` : "", unit: "cleaned", heading: `Cleaned ${nameOf(scan.root)}`, lines: [
      [edited.length, "file cleaned", "files cleaned"], [moved.length, "item moved to the backup", "files and folders moved to the backup"], [kept.length, "left alone", "left alone", true]] });
    untickRest(files, result);
  } catch (error) {
    if (error.halfway) {
      close();
      await startOver();
    }
    complain(error);
  } finally {
    button.disabled = false;
    button.textContent = "Clean";
  }
}

export async function restore(path, backup) {
  const running = scan.running && (!scan.root || scan.root === path);
  quiet();
  if (running) { // what it has read so far is about to change
    await stopScan();
    await scan.ended;
  }
  const shown = scan.id && scan.root === path && !running;
  try {
    const result = await work("restore", { path, backup, ...(shown && { scan: scan.id }) }, { heading: "Undoing the changes", unit: "put back" });
    const { moved, edited, kept, stopped, found } = result, done = moved.length + edited.length;
    if (found) takeFiles([...moved, ...edited], result);
    const again = [{ label: stopped ? "Put back the rest" : "Try again", run: () => restore(path, backup) }], over = !stopped && !kept.length;
    notice(over ? `Put back ${plural(done, "item")}. The project is as it was before.` : `${stopped ? "Stopped. " : ""}Put back ${plural(done, "item")}. ${kept.length ? "These stayed in the backup:" : "The others are still in the backup."}`,
      { bad: kept.length > 0, list: reasons(kept), actions: over ? [] : again });
    conclude({ heading: stopped ? "Stopped" : "Put back", unit: "put back", stopped, more: leftAlone(kept, "Stayed in the backup"), actions: over ? [] : again,
      lines: [[done, "item put back", "items put back"], [kept.length, "stayed in the backup", "stayed in the backup", true]],
      note: over ? "The project is as it was before." : "What is still in the backup is not lost. You can put it back here, or later under Settings." });
    if (running) startScan({ keepNotice: true });
    else if (shown && !found) await startOver();
  } catch (error) {
    if (error.halfway && shown) await startOver();
    complain(error);
  }
}

let cleaning = false;
dialog.addEventListener("close", () => {
  if (!cleaning) api("cancel", { scan: scan.id }).catch(() => {}); // the scanner need not remember what it was going to change
  cleaning = false;
  dialog.replaceChildren();
});

export async function exportAs(format) {
  $("export-menu").hidePopover();
  try {
    const response = await api("export", { scan: scan.id, format });
    const url = URL.createObjectURL(await response.blob());
    h("a", { href: url, download: `ai-traces.${format}` }).click();
    setTimeout(() => URL.revokeObjectURL(url), 10_000);
  } catch (error) {
    complain(error);
  }
}
