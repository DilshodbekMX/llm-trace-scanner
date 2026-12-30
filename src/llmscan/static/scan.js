// Running a scan and showing how far it is.

import { $, amount, clock, complain, h, nameOf, pathParts, plainButton, plural, quiet, sentence } from "./dom.js";
import { api, ask } from "./api.js";
import { chosenPath, chosenTools, remember, showButton, skipped } from "./form.js";
import { addFindings, mergeFindings, replaceFindings, resetResults, settle, showResults, totals } from "./results.js";
import { filter, scan, setSure } from "./state.js";

const progress = { started: 0, reading: 0, turn: 1, waiting: new Map() };
const last = { path: "", stopped: false }; // the scan that the results are from

/** Go between the first page and the results. */
function show(state) {
  const view = $("view-scan");
  if (view.dataset.state === state) return;
  const change = () => { view.dataset.state = state; };
  if (document.startViewTransition && !matchMedia("(prefers-reduced-motion: reduce)").matches) document.startViewTransition(change);
  else change();
}

export async function startScan({ keepNotice = false } = {}) {
  if (scan.running) return;
  const path = chosenPath();
  if (!path) return $("path").focus();
  let end;
  if (!keepNotice) quiet();
  Object.assign(scan, {
    id: crypto.randomUUID(), root: "", running: true, stopping: false, summary: "", ended: new Promise((resolve) => { end = resolve; }),
    findings: [], kept: new Set(), hidden: new Set(),
  });
  Object.assign(progress, { started: Date.now(), reading: 0, turn: 1, waiting: new Map() });
  location.hash = "scan";
  $("none").hidden = true;
  $("ticks").replaceChildren();
  resetResults();
  showProgress({ path: "", files_listed: 0, share: null, found: [] });
  showButton();
  const watch = setInterval(showClock, 1000);

  let result = null;
  try {
    const response = await api("scan", { id: scan.id, path, tools: [...chosenTools], exclude: skipped() });
    remember(path);
    show("work");
    $("progress").hidden = false;
    for await (const message of messages(response.body)) {
      if (message.type === "start") scan.root = message.root;
      else if (message.type === "progress") {
        addFindings(message.found);
        showProgress(message);
      } else if (message.type === "error") throw new Error(sentence(message.message));
      else if (message.type === "done") result = message;
    }
    if (!result) throw new Error("The scan was cut off. Look in the terminal to see whether the scanner is still running.");
  } catch (error) {
    complain(error);
    if (!scan.findings.length) show("start");
  } finally {
    clearInterval(watch);
    scan.running = false;
    $("progress").hidden = true;
    if (result) showDone(path, result);
    showButton();
    settle();
    end();
  }
}

/** The messages of the scanner, one JSON object per line. */
export async function* messages(body) {
  const reader = body.pipeThrough(new TextDecoderStream()).getReader();
  let rest = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return;
    const lines = (rest + value).split("\n");
    rest = lines.pop();
    for (const line of lines) yield JSON.parse(line);
  }
}

export async function stopScan() {
  if (!scan.running || scan.stopping) return;
  scan.stopping = true;
  showButton();
  try {
    await api("stop", { scan: scan.id });
  } catch (error) {
    complain(error);
  }
}

/* Progress */

/** "3 of 41 MB", which is what the percentage goes by, because a big file takes longer than a small one. */
function megabytes(done, total) {
  const digits = total < 1e7 ? 1 : 0;
  return `${amount((done / 1e6).toFixed(digits))} of ${amount((total / 1e6).toFixed(digits))} MB`;
}

function remaining(share) {
  const spent = (Date.now() - progress.reading) / 1000;
  if (share < 0.02 || spent < 2) return "";
  const left = (spent * (1 - share)) / share;
  if (left < 5) return ", a few seconds left";
  if (left < 55) return `, about ${Math.ceil(left / 5) * 5} seconds left`;
  return `, about ${plural(Math.round(left / 60) || 1, "minute")} left`;
}

const showClock = () => { $("numbers").lastElementChild.textContent = clock((Date.now() - progress.started) / 1000); };

function showProgress({ path, share, found, ...p }) {
  const reading = share !== null;
  if (reading && !progress.reading) progress.reading = Date.now();
  progress.share = share;
  $("percent").textContent = reading ? `${Math.floor(share * 100)}%` : "";
  $("phase").textContent = reading ? `Reading files${remaining(share)}` : "Listing files";
  if (reading) $("bar").value = share;
  else $("bar").removeAttribute("value");
  if (reading && found.length) addTick(share, found.length);
  const { clean, sentences, reported } = totals();
  $("numbers").replaceChildren(...[
    reading ? `${amount(p.files_done)} of ${plural(p.files_listed, "file")}` : `${plural(p.files_listed, "file")} so far`,
    reading && megabytes(p.bytes_done, p.bytes_total), plural(clean + sentences + reported, "trace"), "",
  ].filter((part) => part !== false).map((part) => h("span", {}, part)));
  showClock();
  const [folder, file] = pathParts(path);
  $("now-folder").textContent = folder.textContent;
  $("now-file").textContent = file.textContent;
  document.title = `${reading ? `${Math.floor(share * 100)}%` : "Listing"} - ${nameOf(scan.root || chosenPath())}`;
}

/** Mark the place in the bar where traces turned up. */
function addTick(share, count) {
  const at = String(Math.min(Math.floor(share * 200), 199));
  const ticks = $("ticks");
  let tick = ticks.querySelector(`[data-at="${at}"]`);
  if (!tick) {
    tick = h("i", { "data-at": at });
    tick.style.left = `${at / 2}%`;
    tick.style.opacity = "0";
    ticks.append(tick);
  }
  tick.style.opacity = String(Math.min(1, Number(tick.style.opacity) + 0.4 + Math.log10(count) * 0.3));
}

/* The end */

function showDone(path, result) {
  const spent = result.elapsed < 0.1 ? "less than 0.1 s" : result.elapsed < 60 ? `${result.elapsed.toFixed(1)} s` : clock(result.elapsed);
  const parts = [`Checked ${plural(result.files_scanned, "file")} in ${spent}`];
  const left = Object.entries(result.skipped).map(([why, count]) => `${plural(count, "file")} (${why})`);
  const folders = Object.keys(result.skipped_dirs).sort();
  if (folders.length) left.push(`folders named ${folders.join(", ")}`);
  if (left.length) parts.push(`skipped ${left.join(", ")}`);
  if (result.suppressed) parts.push(`${amount(result.suppressed)} hidden by .llmscanignore`);
  const many = (result.too_many ?? []).map((what) => ` ${what} is in more than 10,000 places, and the others are not listed.`);
  scan.summary = `${result.stopped ? "Stopped before the end. " : ""}${parts.join(", ")}.${many.join("")}`;
  Object.assign(last, { path, stopped: result.stopped });
  showOutcome();
}

/** Some files have changed. Look at them again, but not at everything else, which can take long. */
export async function scanAgain(paths) {
  const result = await ask("again", { scan: scan.id, paths });
  inTurn(result.turn, () => replaceFindings(paths, result));
}

/** What has changed in the results after the user has added or removed a phrase. */
export const takeFindings = (result) => inTurn(result.turn, () => mergeFindings(result));

/** The scanner numbers its changes to the results, and they have to be made here in the same order. */
function inTurn(turn, change) {
  progress.waiting.set(turn ?? progress.turn, change); // versions before 2.2 have no numbers
  while (progress.waiting.has(progress.turn)) {
    progress.waiting.get(progress.turn)();
    progress.waiting.delete(progress.turn++);
  }
  showOutcome();
}

/** Say so when nothing was found or nothing is left. */
function showOutcome() {
  const { clean, sentences, reported, names } = totals(), { path, stopped } = last;
  if (!stopped) remember(path, { clean, sentences, reported });
  const found = clean + sentences + reported > 0 || (names > 0 && filter.sure.has("low"));
  $("none").hidden = found;
  showResults(found);
  if (found) return;
  const [title, text] = $("none").querySelectorAll("h1, p");
  $("none").classList.toggle("partial", stopped);
  $("none").querySelector("use").setAttribute("href", stopped ? "#i-about" : "#i-check");
  title.textContent = stopped ? "No AI traces so far" : `No AI traces in ${nameOf(scan.root)}`;
  text.replaceChildren(scan.summary, ...(names ? [` ${plural(names, "place")} only ${names === 1 ? "names" : "name"} an AI tool or model, which proves nothing on its own. `,
    plainButton(names === 1 ? "Show it" : "Show them", () => { $("none").hidden = true; showResults(true); setSure("low", true); })] : []));
}
