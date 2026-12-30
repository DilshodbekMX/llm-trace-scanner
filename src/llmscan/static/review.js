// What happens to the results: review, clean, undo and export.

import { $, amount, complain, h, icon, iconButton, nameOf, notice, pathParts, plural, quiet, sentence } from "./dom.js";
import { api } from "./api.js";
import { codeLines } from "./detail.js";
import { chosen, renderCounts } from "./results.js";
import { openFolder, startScan, stopScan, takeFiles } from "./scan.js";
import { info, scan } from "./state.js";
import { conclude, dismiss, work } from "./work.js";

const dialog = $("dialog");
const close = () => dialog.close();

export function part(sign, title, count, ...content) {
  return count ? h("section", {}, h("h3", {}, icon(sign), title, h("b", {}, amount(count))), content) : null;
}

export const fileList = (items) => h("ul", {}, items.map(([path, note]) => h("li", {}, h("code", { className: "path" }, pathParts(path)), note ? h("span", { className: "note" }, note) : null)));

export function editedFile({ path, count, diff, more }, open, unit = "trace", remark = null) {
  return h("details", { open },
    h("summary", {}, icon("right"), h("code", { className: "path" }, pathParts(path)), remark, h("span", { className: "note" }, plural(count, unit))),
    h("div", { className: "code" }, codeLines(diff), more ? h("div", { className: "note" }, h("span", {}, `and ${plural(more, "more line")}`)) : null));
}

/* What is held back, and what the user can allow */

/** The names of all who own something, such as "root" or "root and ann". */
const ownersOf = (items) => [...new Set(items.map(({ lock }) => lock.owner))].join(" and ");
/** Why something was held back, for as long as the user looks at it. */
const heldNote = ({ why = {}, lock }) => [why.pinned && h("span", { className: "caution" }, icon("alert"), "checksum recorded"),
  lock && h("span", { className: "caution" }, icon("lock"), lock.own ? "read-only" : `belongs to ${lock.owner}`)].filter(Boolean);

const ALLOW = {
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
  button.disabled = true;
  button.textContent = "Preparing the review";
  let plan;
  try {
    plan = await work("preview", { scan: scan.id, selected }, { heading: "Preparing the review", unit: "checked" });
  } catch (error) {
    return complain(error);
  } finally {
    renderCounts();
  }
  dismiss();
  if (!plan.stopped) showReview(plan, selected);
}

function showReview({ moves, edits, kept, held, all_lists: allLists }, selected) {
  const allowed = new Set(), unsure = !allLists && h("p", { className: "wide" }, "The project is too large to look for recorded checksums in all of it, so these changes may break one.");
  const note = h("p"), body = h("div", { className: "changes" });
  const go = h("button", { type: "button", className: "primary", onclick: () => clean(selected, [...allowed], go) }, "Clean");
  const boxes = Object.entries(ALLOW).map(([reason, { label, note: say }]) => {
    const items = held.filter(({ why }) => reason in why), text = h("small", {}, say(items, false));
    if (!items.length || (reason === "locked" && !info.asks && !items.some(({ lock }) => lock.own))) return items.length ? h("p", { className: "wide" }, say(items, false)) : null;
    return h("label", { className: "allow wide" }, h("input", { type: "checkbox", onchange: ({ target }) => {
      if (target.checked) allowed.add(reason);
      else allowed.delete(reason);
      text.textContent = say(items, target.checked);
      show();
      target.focus();
    } }), h("span", {}, label, text));
  });

  const nodes = new Map(); // what the user has opened stays open
  const nodeOf = (edit, open) => {
    if (!nodes.has(edit)) nodes.set(edit, editedFile(edit, open, "trace", heldNote(edit)));
    return nodes.get(edit);
  };
  const isFree = ({ why, lock }) => Object.keys(why).every((reason) => allowed.has(reason)) && (!lock || lock.own || info.asks);

  function show() {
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
    dialog.classList.toggle("narrow", !side.length || !diffs);
    body.replaceChildren(...[...boxes, total > 0 && unsure, side.length > 0 && h("div", {}, side), diffs && h("div", {}, diffs)].filter(Boolean));
    body.scrollTop = at;
    note.textContent = total ? "Originals are kept in .llmscan-backup, so this can be undone." : boxes.some(Boolean) ? "Nothing is cleaned unless you allow it above." : "None of these can be cleaned.";
    go.disabled = !total;
  }
  show();
  dialog.replaceChildren(
    h("header", {}, h("h2", { id: "dialog-title" }, "Review the changes"), iconButton("close", "Close", close)),
    h("div", { className: "notices", role: "status" }), body,
    h("footer", {}, note, h("button", { type: "button", onclick: close }, "Cancel"), go));
  dialog.showModal();
  (go.disabled ? dialog.querySelector("footer button") : go).focus();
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

async function clean(selected, insist, button) {
  button.disabled = true;
  button.textContent = "Cleaning";
  try {
    const result = await work("clean", { scan: scan.id, selected, insist }, { heading: `Cleaning ${nameOf(scan.root)}`, unit: "cleaned", kind: "clean" });
    const { moved, edited, kept, stopped, backup } = result;
    if (stopped && !backup) return dismiss(); // nothing was changed yet, so this is the review again
    cleaning = true;
    close();
    const done = [moved.length && `${plural(moved.length, "item")} moved`, edited.length && `${plural(edited.length, "file")} edited`].filter(Boolean);
    tell(result, { did: done.length ? `Cleaned: ${done.join(", ")}.` : "", unit: "cleaned", heading: `Cleaned ${nameOf(scan.root)}`, lines: [
      [edited.length, "file cleaned", "files cleaned"], [moved.length, "item moved to the backup", "files and folders moved to the backup"], [kept.length, "left alone", "left alone", true]] });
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
