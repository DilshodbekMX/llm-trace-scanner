// What happens to the results: review, clean, undo and export.

import { $, amount, complain, h, icon, iconButton, notice, pathParts, plural, sentence } from "./dom.js";
import { api, ask } from "./api.js";
import { codeLines } from "./detail.js";
import { chosen, renderCounts } from "./results.js";
import { openFolder, scanAgain, startScan, stopScan } from "./scan.js";
import { info, scan } from "./state.js";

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

export async function review(pinned = false) {
  const selected = chosen();
  const button = $("review");
  button.disabled = true;
  button.textContent = "Preparing the review";
  let plan;
  try {
    plan = await ask("preview", { scan: scan.id, selected, pinned });
  } catch (error) {
    close();
    return complain(error);
  } finally {
    renderCounts();
  }
  const { moves, edits, kept, all_lists: allLists } = plan;
  const total = moves.length + edits.length;
  const go = h("button", { type: "button", className: "primary", disabled: !total, onclick: () => clean(selected, pinned, go) }, "Clean");
  const allow = (plan.pinned || pinned) && h("label", { className: "allow wide" },
    h("input", { type: "checkbox", checked: pinned, onchange: (event) => { event.target.disabled = true; review(event.target.checked); } }),
    h("span", {}, "Also change files whose checksum is recorded",
      h("small", {}, pinned ? "Checks against those checksums will fail after this." : `${plural(plan.pinned, "file")} left alone, because a check against the recorded checksum would fail after the change.`)));
  const unsure = total > 0 && !allLists && h("p", { className: "wide" }, "The project is too large to look for recorded checksums in all of it, so these changes may break one.");
  const side = [
    part("backup", "Moved to the backup", moves.length, fileList(moves.map(({ path, files }) => [path, path.endsWith("/") && plural(files, "file")]))),
    part("see", "Left alone", kept.length, fileList(kept.map(([path, reason]) => [path, sentence(reason)]))),
  ].filter(Boolean);
  const diffs = part("erase", "Edited", edits.length, edits.map((edit, i) => editedFile(edit, i < 20)));

  dialog.classList.toggle("narrow", !side.length || !diffs);
  dialog.replaceChildren(
    h("header", {}, h("h2", { id: "dialog-title" }, "Review the changes"), iconButton("close", "Close", close)),
    h("div", { className: "changes" }, allow, unsure, side.length ? h("div", {}, side) : null, diffs && h("div", {}, diffs)),
    h("footer", {}, h("p", {}, total ? "Originals are kept in .llmscan-backup, so this can be undone." : "None of these can be cleaned."),
      h("button", { type: "button", onclick: close }, "Cancel"), go));
  if (!dialog.open) dialog.showModal();
  (total ? go : dialog.querySelector("footer button")).focus();
}

export const reasons = (kept) => kept.map(([path, reason]) => `${path}: ${reason}`);

/** Show what is left in files that have changed. */
export const lookAgain = (paths) => scanAgain(paths).catch(() => (info.recent ? openFolder(scan.root, { keepNotice: true, again: true }) : startScan({ keepNotice: true }))); // it may know them no more

async function clean(selected, pinned, button) {
  button.disabled = true;
  button.textContent = "Cleaning";
  try {
    const { root, backup, moved, edited, kept } = await ask("clean", { scan: scan.id, selected, pinned });
    await lookAgain([...moved, ...edited]);
    const done = [moved.length && `${plural(moved.length, "item")} moved`, edited.length && `${plural(edited.length, "file")} edited`].filter(Boolean);
    notice(done.length ? `Cleaned: ${done.join(", ")}.${kept.length ? ` ${plural(kept.length, "item")} left alone:` : ""}` : "Nothing was changed:", {
      bad: !done.length, list: reasons(kept), actions: backup ? [{ label: "Undo", run: () => restore(root, backup) }] : [],
    });
  } catch (error) {
    complain(error);
  } finally {
    close();
  }
}

export async function restore(path, backup) {
  const running = scan.running && (!scan.root || scan.root === path);
  if (running) { // what it has read so far is about to change
    await stopScan();
    await scan.ended;
  }
  try {
    const { moved, edited, kept } = await ask("restore", { path, backup });
    const back = plural(moved.length + edited.length, "item");
    notice(kept.length ? `Put back ${back}. These stayed in the backup:` : `Put back ${back}. The project is as it was before.`, { bad: kept.length > 0, list: reasons(kept) });
    if (running) startScan({ keepNotice: true });
    else if (scan.root === path) await lookAgain([...moved, ...edited]);
  } catch (error) {
    complain(error);
  }
}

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
