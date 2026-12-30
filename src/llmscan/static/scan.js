// Running a scan and showing how far it is, or coming back to the results of an earlier one.

import { $, amount, clock, complain, date, h, nameOf, pathParts, plainButton, plural, quiet, sentence } from "./dom.js";
import { api, ask, meta, tab } from "./api.js";
import { chosenPath, chosenTools, fillIn, remember, rememberResults, showApplied, showButton, showOpening, skipped } from "./form.js";
import { addFindings, mergeFindings, renderCounts, replaceFindings, resetResults, settle, showResults, totals } from "./results.js";
import { filter, info, scan, setSure } from "./state.js";

const job = { id: "", away: null, started: 0, reading: 0 }; // what the scanner is doing now
const last = { stopped: false, kept: false }; // the scan that the results are from
const changes = { turn: 1, waiting: new Map() }; // of its results

/** Go between the first page and the results. */
function show(state) {
  const view = $("view-scan");
  if (view.dataset.state === state) return;
  const change = () => { view.dataset.state = state; };
  if (document.startViewTransition && !matchMedia("(prefers-reduced-motion: reduce)").matches) document.startViewTransition(change);
  else change();
}

/** The messages of the scanner, one JSON object per line. */
async function* messages(body) {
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

/** Ask the scanner for something that takes a while. What it says in the meantime is taken one by one, and its last message is the result. */
export async function follow(name, body, take, signal) {
  const response = await api(name, body, signal);
  for await (const message of messages(response.body)) {
    if (message.type === "error") throw new Error(sentence(message.message));
    if (message.type === "done") return message;
    take(message);
  }
  throw new Error("This was cut off. Look in the terminal to see whether the scanner is still running.");
}

/* One thing at a time */

/** Do what fills the page with results, of a new scan or of the one that a folder is opened with. Until the scanner has accepted it, the page stays as it is. */
async function run(opening, work) {
  let end;
  Object.assign(scan, { running: true, opening: opening !== "", stopping: false, ended: new Promise((resolve) => { end = resolve; }) });
  Object.assign(job, { id: crypto.randomUUID(), away: new AbortController(), started: Date.now(), reading: 0 });
  showOpening(opening);
  showButton();
  renderCounts();
  const watch = setInterval(showClock, 1000);
  try {
    await work();
  } catch (error) {
    if (!job.away.signal.aborted) complain(error);
    if (opening && scan.id === job.id) makeRoom("", "");
    if (!scan.findings.length) show("start");
  }
  clearInterval(watch);
  Object.assign(scan, { running: false, opening: false });
  $("progress").hidden = true;
  if (scan.summary) showOutcome();
  showOpening("");
  showButton();
  showApplied();
  settle();
  end();
}

/** The results on the page make room for others. */
function makeRoom(id, root) {
  if (scan.id && info.recent) api("leave", { scan: scan.id }).catch(() => {}); // the scanner need not remember them either
  Object.assign(scan, { id, root, summary: "", outdated: false, findings: [], kept: new Set(), hidden: new Set() });
  Object.assign(changes, { turn: 1, waiting: new Map() });
  tab.set("open", root);
  $("none").hidden = true;
  $("ticks").replaceChildren();
  resetResults();
  showOpening(scan.opening ? root : "");
}

export async function stopScan() {
  if (!scan.running || scan.stopping) return;
  scan.stopping = true;
  showButton();
  if (scan.opening) return job.away.abort();
  await api("stop", { scan: job.id }).catch(complain);
}

export async function startScan({ keepNotice = false } = {}) {
  if (scan.running) return;
  const path = chosenPath();
  if (!path) return $("path").focus();
  if (!keepNotice) quiet();
  location.hash = "scan";
  await run("", async () => {
    const result = await follow("scan", { id: job.id, path, tools: [...chosenTools], exclude: skipped() }, (message) => {
      if (message.type === "start") {
        makeRoom(job.id, message.root);
        if (path === chosenPath() && path !== message.root) fillIn(message.root, { exclude: $("exclude").value });
        remember(message.root);
        showProgress({ path: "", files_listed: 0, share: null, found: [] });
        $("progress").hidden = false;
        show("work");
      } else {
        addFindings(message.found);
        showProgress(message);
      }
    });
    const { stopped, kept = !stopped } = result; // a scanner that is older than this page does not keep any
    Object.assign(last, { stopped, kept });
    scan.summary = `${stopped ? "Stopped before the end. " : ""}${told(result)}${kept || !info.recent ? "" : stopped ? " What the last full scan has found is still there, under Recent folders." : " This could not be kept for later. The terminal says why."}`;
    if (kept) rememberResults(scan.root, { stopped, ...(info.recent && { when: job.started / 1000 }) });
  });
}

/** Show what the last scan of a folder has found. No new scan is needed for that, only files that have changed since are read again. */
export async function openFolder(path, { stay = false, keepNotice = false, again = false } = {}) {
  if (!stay) location.hash = "scan";
  if (!info.recent || (scan.root === path && (scan.running || (!last.stopped && !again)))) return fillIn(path); // a scanner that is older than this page does not keep any
  if (scan.running) return;
  if (!keepNotice) quiet();
  await run(path, async () => {
    const result = await follow("open", { id: job.id, path }, (message) => {
      if (message.type === "start") {
        makeRoom(job.id, message.root);
        fillIn(message.root, { exclude: message.exclude.join(", "), tools: message.tools });
        show("work");
      } else if (message.type === "found") {
        const first = scan.findings.length;
        for (const at of message.hidden) scan.hidden.add(first + at);
        addFindings(message.found);
      } else {
        showProgress(message);
        $("progress").hidden = Date.now() - job.started < 500; // most of the time there is not much to read
      }
    }, job.away.signal);
    if (result.nothing) return showNothing(path);
    const { when, stopped, version, outdated } = result;
    Object.assign(last, { stopped, kept: true });
    scan.outdated = outdated;
    scan.summary = `Scanned ${date(when * 1000)}. ${stopped ? "Stopped before the end. " : ""}${told(result)} To find what is new since then, scan again.${
      version === meta("version") ? "" : ` That was version ${version} of the scanner, and this one is ${meta("version")}.`}`;
    rememberResults(scan.root, { stopped, when });
  });
}

/* Progress */

/** "3 of 41 MB", which is what the percentage goes by, because a big file takes longer than a small one. */
function megabytes(done, total) {
  const digits = total < 1e7 ? 1 : 0;
  return `${amount((done / 1e6).toFixed(digits))} of ${amount((total / 1e6).toFixed(digits))} MB`;
}

/** How much longer it takes, in words that go on from others. */
export function remaining(since, share) {
  const spent = (Date.now() - since) / 1000;
  if (share < 0.02 || spent < 2) return "";
  const left = (spent * (1 - share)) / share;
  if (left < 5) return ", a few seconds left";
  if (left < 55) return `, about ${Math.ceil(left / 5) * 5} seconds left`;
  return `, about ${plural(Math.round(left / 60) || 1, "minute")} left`;
}

const showClock = () => { $("numbers").lastElementChild.textContent = clock((Date.now() - job.started) / 1000); };

function showProgress({ path, share, found, ...p }) {
  const reading = share !== null, what = scan.opening ? "files that have changed" : "files";
  if (reading && !job.reading) job.reading = Date.now();
  $("percent").textContent = reading ? `${Math.floor(share * 100)}%` : "";
  $("phase").textContent = reading ? `Reading ${what}${remaining(job.reading, share)}` : `Listing ${what}`;
  if (reading) $("bar").value = share;
  else $("bar").removeAttribute("value");
  if (reading && found.length) addTick(share, found.length);
  const { clean, sentences, reported } = totals();
  $("numbers").replaceChildren(...[
    reading ? `${amount(p.files_done)} of ${plural(p.files_listed, "file")}` : `${plural(p.files_listed, "file")} so far`,
    reading && megabytes(p.bytes_done, p.bytes_total), !scan.opening && plural(clean + sentences + reported, "trace"), "",
  ].filter((part) => part !== false).map((part) => h("span", {}, part)));
  showClock();
  const [folder, file] = pathParts(path);
  $("now-folder").textContent = folder.textContent;
  $("now-file").textContent = file.textContent;
  document.title = `${reading ? `${Math.floor(share * 100)}%` : "Listing"} - ${nameOf(scan.root)}`;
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

/** What a scan has done. */
function told({ elapsed, files_scanned: files, skipped: left, skipped_dirs: dirs, suppressed, too_many: tooMany = [] }) {
  const spent = elapsed < 0.1 ? "less than 0.1 s" : elapsed < 60 ? `${elapsed.toFixed(1)} s` : clock(elapsed), folders = Object.keys(dirs).sort();
  const passedOver = [...Object.entries(left).map(([why, count]) => `${plural(count, "file")} (${why})`), ...(folders.length ? [`folders named ${folders.join(", ")}`] : [])];
  return [`Checked ${plural(files, "file")} in ${spent}`, passedOver.length && `skipped ${passedOver.join(", ")}`, suppressed && `${amount(suppressed)} hidden by .llmscanignore`]
    .filter(Boolean).join(", ") + [".", ...tooMany.map((what) => ` ${what} is in more than 10,000 places, and the others are not listed.`)].join("");
}

/** Some files have changed. Look at them again, but not at everything else, which can take long. */
export async function scanAgain(paths) {
  takeFiles(paths, await ask("again", { scan: scan.id, paths }));
}

/** What is in some files after they have changed. */
export function takeFiles(paths, result) {
  const all = new Set([...paths, ...result.found.map(({ finding }) => finding.path)]); // a folder may be back that has several results
  inTurn(result.turn, () => replaceFindings([...all], result));
}

/** What has changed in the results after the user has added or removed a phrase. */
export const takeFindings = (result) => inTurn(result.turn, () => mergeFindings(result));

/** The scanner numbers its changes to the results, and they have to be made here in the same order. */
function inTurn(turn, change) {
  changes.waiting.set(turn ?? changes.turn, change); // versions before 2.2 have no numbers
  while (changes.waiting.has(changes.turn)) {
    changes.waiting.get(changes.turn)();
    changes.waiting.delete(changes.turn++);
  }
  showOutcome();
}

/** Say so when nothing was found or nothing is left. */
function showOutcome() {
  const { clean, sentences, reported, names } = totals();
  if (last.kept) rememberResults(scan.root, { clean, sentences, reported });
  const found = clean + sentences + reported > 0 || (names > 0 && filter.sure.has("low"));
  $("none").hidden = found;
  showResults(found);
  if (!found) showNone(last.stopped ? "No AI traces so far" : `No AI traces in ${nameOf(scan.root)}`, last.stopped, scan.summary, ...(names ? [` ${plural(names, "place")} only ${names === 1 ? "names" : "name"} an AI tool or model, which proves nothing on its own. `,
    plainButton(names === 1 ? "Show it" : "Show them", () => { $("none").hidden = true; showResults(true); setSure("low", true); })] : []));
}

function showNone(title, open, ...content) {
  const [heading, text] = $("none").querySelectorAll("h1, p");
  $("none").hidden = false;
  $("none").classList.toggle("partial", open);
  $("none").querySelector("use").setAttribute("href", open ? "#i-about" : "#i-check");
  heading.textContent = title;
  text.replaceChildren(...content);
}

/** A folder that was scanned before the scanner kept anything, or so long ago that others have taken its place. */
function showNothing(path) {
  makeRoom("", "");
  fillIn(path);
  show("work");
  showNone(`The last scan of ${nameOf(path)} was not kept`, true, "Scan it once more. From then on, its results open right away. ", plainButton("Scan now", () => startScan()));
}
