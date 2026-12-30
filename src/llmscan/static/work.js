// Long work on many files, such as cleaning: a window with a chart shows how far it is, and what came of it.

import { $, amount, clock, fill, h, icon, keep, keyOf, nameOf, pathParts } from "./dom.js";
import { api } from "./api.js";
import { renderCounts } from "./results.js";
import { follow, remaining } from "./scan.js";
import { info, scan } from "./state.js";

const SHORT = 400, LONG = 1000, PAUSE = 600; // ms: work that is not worth a window, work that is, and until a new button can be clicked
const GAP = 0.6, SLIVER = 1; // between the two parts of the ring, and how much of the smaller one is still to be seen, in percent

const STEPS = {
  lists: "Look for recorded checksums", check: "Work out the changes", unlock: "Ask for your password", find: "Look for the words",
  copy: "Save the originals", change: "Clean the files", move: "Move AI files to the backup", back: "Put the files back",
};
const CHANGES = new Set(["change", "move", "back"]); // before these steps, nothing has been changed

const dialog = $("work"), stopButton = $("work-stop"), title = $("work-title");
let now = null; // what is under way
let counts = {}; // of files, for each step: how many are done, and of how many
let rows = []; // of the folders

/**
 * Have the scanner do something with many files. Its last message is the result. When that takes a while a window opens,
 * and stays open until it is told what came of it, or that there is nothing to tell.
 */
export async function work(name, body, { heading, unit, kind = "", names = {} }) {
  if (now) throw new Error("Something else is still under way. Try it again when that is over.");
  const mine = now = { id: crypto.randomUUID(), heading, unit, kind, names, started: Date.now(), reading: 0, latest: null, shown: false, stopping: false };
  [counts, rows] = [{}, []];
  const watch = setInterval(look, 200);
  try {
    return await follow(name, { ...body, work: mine.id }, (message) => {
      mine.latest = message;
      if (message.share !== null) mine.reading ||= Date.now();
      counts[message.step] = [message.files_done, message.files_listed];
      look();
      if (mine.shown) draw();
    });
  } catch (error) {
    dismiss();
    error.halfway = CHANGES.has(mine.latest?.step);
    throw error;
  } finally {
    clearInterval(watch);
    now = null;
  }
}

/** Open the window when this is going to take longer than a moment. If it is still open from before, it is used again. */
function look() {
  if (now.shown) return showClock();
  const spent = Date.now() - now.started, { step, share } = now.latest ?? {};
  if ((dialog.open && now.latest) || step === "unlock" || spent > LONG || (share && spent > SHORT && (spent * (1 - share)) / share > SHORT)) begin();
}

function begin() {
  now.shown = true;
  title.textContent = now.heading;
  Object.assign(dialog.dataset, { state: "work", kind: now.kind });
  for (const id of ["work-steps", "work-more", "work-note", "work-actions"]) $(id).replaceChildren();
  $("work-folders").hidden = true;
  $("work-now").hidden = false;
  stopButton.hidden = false;
  stopButton.disabled = false;
  setRing(0);
  $("work-unit").textContent = now.unit;
  $("work-ring").ariaValueNow = 0;
  showPath("");
  if (!dialog.open) dialog.showModal();
  title.focus();
  if (now.latest) draw();
  else setMiddle("0%");
  showClock();
}

/* How far it is */

function draw() {
  const { step, steps, share, path, folders } = now.latest, percent = Math.floor((share ?? 0) * 100), asking = step === "unlock";
  setRing(share ?? 0);
  setMiddle(asking ? "" : `${percent}%`);
  $("work-unit").textContent = asking ? "password" : now.unit;
  $("work-ring").ariaValueNow = percent;
  showSteps(steps, steps.indexOf(step));
  showFolders(folders);
  showPath(path);
  $("work-now").hidden = asking;
  $("work-note").textContent = asking ? askedFor() : "";
  stopButton.textContent = now.stopping ? "Stopping" : CHANGES.has(step) ? "Stop" : "Cancel";
  document.title = `${asking ? "Password" : `${percent}%`} - ${now.heading}`;
  say(asking ? $("work-note").textContent : `${nameFor(step)}${percent >= 25 ? `, ${percent - (percent % 25)}%` : ""}`);
}

/** What happens when a file of somebody else has to be changed. */
export const askedFor = () => `The system asks for your password ${info.asks === "terminal" ? "in the terminal in which you have started the scanner" : "in a window of its own"}. The scanner does not get to see it.`;

const nameFor = (step) => now.names[step] ?? STEPS[step];

/** The ring has two parts: what is done, and the rest. None of them is too small to be seen, unless there is nothing of it. */
function setRing(share) {
  const both = share > 0 && share < 1, gap = both ? GAP : 0;
  const done = both ? Math.min(Math.max(share * 100, SLIVER), 100 - 2 * gap - SLIVER) : share * 100;
  const [rest, part] = $("work-ring").querySelectorAll("circle");
  part.style.strokeDasharray = `0 0 ${done} 100`;
  rest.style.strokeDasharray = `0 ${done + gap} ${Math.max(100 - done - 2 * gap, 0)} 100`;
}

/** What stands in the ring. Without a text, it is a lock. */
function setMiddle(text) {
  const middle = $("work-share");
  if (middle.textContent !== text || !middle.childNodes.length) middle.replaceChildren(text || icon("lock"));
}

function showSteps(steps, at) {
  const items = keep("work-steps", steps, () => h("li", {}, h("i"), h("span"), h("small")));
  steps.forEach((step, i) => {
    const [sign, text, count] = items[i].children, state = i < at ? "done" : i > at ? "next" : "now", [done, listed] = counts[step] ?? [];
    if (items[i].dataset.state !== state) sign.replaceChildren(...(state === "done" ? [icon("check")] : []));
    items[i].dataset.state = state;
    items[i].ariaCurrent = state === "now" ? "step" : null;
    text.textContent = nameFor(step);
    count.textContent = !listed ? "" : state === "now" ? `${amount(done)} of ${amount(listed)}` : amount(listed);
  });
  fill($("work-steps"), items);
}

/** One bar for each folder. All are of the same length, so that a small folder can be seen as well. */
function showFolders(folders) {
  rows = folders?.rows ?? [];
  const section = $("work-folders"), nameOfRow = (name) => name ?? "Other folders";
  section.hidden = rows.length < 2;
  if (section.hidden) return;
  fill(section.firstElementChild, folders.above ? ["By folder in ", h("span", { className: "mono" }, folders.above)] : ["By folder"]);
  const nodes = keep("work-folders", rows.map(([name]) => `${folders.above}\n${name}`), () => h("li", {}, h("span"), h("span", { className: "share" }, h("i")), h("b")));
  rows.forEach(([name, files, done], i) => {
    const [text, bar, number] = nodes[i].children;
    text.textContent = name === "" ? "Directly here" : nameOfRow(name);
    text.className = name ? "mono" : "";
    text.title = text.textContent;
    bar.firstChild.style.width = done > 0 && done < files ? `clamp(3px, ${(done / files) * 100}%, 100% - 6px)` : done ? "100%" : "0";
    number.textContent = `${amount(done)} of ${amount(files)}`;
  });
  fill(section.lastElementChild, nodes);
}

function showPath(path) {
  const [folder, file] = pathParts(path);
  const [before, name] = $("work-now").children;
  before.textContent = folder.textContent;
  name.textContent = file.textContent || "\u00a0"; // the line is there from the start, so that nothing moves
}

function showClock() {
  if (!now) return;
  const share = now.latest?.share;
  $("work-time").textContent = `${clock((Date.now() - now.started) / 1000)}${share ? remaining(now.reading, share) : ""}`;
}

/** For those who cannot see it. */
function say(text) {
  if ($("work-said").textContent !== text) $("work-said").textContent = text;
}

/** End it after the file that it is at. */
function stop() {
  if (!now || now.stopping) return;
  now.stopping = stopButton.disabled = true;
  stopButton.textContent = "Stopping";
  api("stop", { work: now.id }).catch(() => {}); // if the scanner has ended, the work itself says so
}

/* What came of it */

/** Close the window, because there is nothing more to say in it. */
export function dismiss() {
  if (dialog.open) dialog.close();
}

/**
 * Show in the window what was done, if it is open. Each line has a number, the words for one and for more, and whether that
 * is what stays as it was. The ring and its colours stand for the same numbers.
 */
export function conclude({ heading, unit, lines, note, stopped = false, more = null, actions = [] }) {
  if (!dialog.open) return;
  const told = lines.reduce((sum, [count]) => sum + count, 0), files = rows.reduce((sum, [, count]) => sum + count, 0);
  const all = [...lines, stopped && [Math.max(files - told, 0), `not ${unit} yet`, `not ${unit} yet`, true]].filter((line) => line && line[0]);
  const done = all.reduce((sum, [count, , , rest]) => sum + (rest ? 0 : count), 0), whole = all.reduce((sum, [count]) => sum + count, 0);
  dialog.dataset.state = "over";
  title.textContent = heading;
  document.title = heading.includes(nameOf(scan.root)) ? heading : `${heading} - ${nameOf(scan.root)}`;
  setRing(whole ? done / whole : 1);
  setMiddle(amount(done));
  $("work-ring").ariaValueNow = whole ? Math.floor((done / whole) * 100) : 100;
  $("work-unit").textContent = unit;
  $("work-steps").replaceChildren(...all.map(([count, one, many, rest]) => h("li", { "data-state": rest ? "rest" : "over" }, h("i"), h("span", {}, h("b", {}, amount(count)), " ", count === 1 ? one : many))));
  $("work-note").textContent = note;
  say(`${heading}: ${all.map(([count, one, many]) => `${amount(count)} ${count === 1 ? one : many}`).join(", ")}`);
  $("work-more").replaceChildren(...[more].filter(Boolean));
  $("work-now").hidden = true;
  $("work-time").textContent = `${$("work-time").textContent.split(",")[0]} in total`;
  stopButton.hidden = true;
  const buttons = [...actions.map(({ label, run }) => h("button", { type: "button", disabled: true, onclick: () => { for (const button of buttons) button.disabled = true; run(); } }, label)),
    h("button", { type: "button", className: "primary", disabled: true, onclick: dismiss }, "Close")];
  $("work-actions").replaceChildren(...buttons);
  title.focus();
  setTimeout(() => { // whoever was about to click on Stop does not want to click on these
    for (const button of buttons) button.disabled = false;
    if (dialog.open && document.activeElement === title) buttons.at(-1).focus({ preventScroll: true });
  }, PAUSE);
}

stopButton.addEventListener("click", stop);
dialog.addEventListener("cancel", (event) => event.preventDefault()); // the key is dealt with below
document.addEventListener("keydown", (event) => {
  if (!dialog.open || keyOf(event) !== "escape") return;
  event.preventDefault();
  if (now) stop();
  else dismiss();
});
dialog.addEventListener("close", () => {
  renderCounts(); // the title of the page is that of the results again
  if (!document.activeElement?.closest("main")) $("review").focus({ preventScroll: true });
});
addEventListener("beforeunload", (event) => { if (now && CHANGES.has(now.latest?.step)) event.preventDefault(); });
