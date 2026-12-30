// The text field of the editor. It is as large as its text and the paper around it scrolls, so that the line numbers
// and the marks, which are drawn behind it, always move with it.

import { $, h, keyOf } from "./dom.js";
import { changeOf, forget, redo, remember, undo } from "./history.js";

const SPARE = 40; // lines that are drawn above and below those in view
const LONG = 100; // lines that the browser is not asked to insert, because it takes too long

const paper = $("editor-paper"), canvas = $("editor-canvas"), behind = $("editor-marks"), numbers = $("editor-numbers"), numberHere = $("editor-here");
const lineHere = h("i", { className: "here" }), ruler = h("i", { className: "ruler" });
export const area = $("editor-text");

export const field = {
  text: "", starts: [0], // where each line starts
  marks: [], found: [], // the parts to point out, each with its start and end, in order
};
let height = 1; // of a line
let drawn = [0, 0]; // the first line that is drawn, and the one after the last
let unit = "    "; // of indentation
let selected = [0, 0]; // before the change that comes next
let inserting = false; // a text that was not typed
const listeners = { typed() {}, moved() {} };

/** Have a function called with every change of the text, and one after every move of the caret. */
export const onField = (functions) => Object.assign(listeners, functions);

function startsOf(text) {
  const starts = [0];
  for (let at = text.indexOf("\n"); at >= 0; at = text.indexOf("\n", at + 1)) starts.push(at + 1);
  return starts;
}

export function fillField(text, marks) {
  Object.assign(field, { text, starts: startsOf(text), marks, found: [] });
  unit = text.match(/^(?:\t| {4}| {2})(?! )/m)?.[0] ?? "    ";
  area.value = text;
  forget();
}

/** The line that a place in the text is in, counted from 0. */
export function lineAt(place) {
  let low = 0, high = field.starts.length;
  while (high - low > 1) {
    const middle = (low + high) >> 1;
    if (field.starts[middle] <= place) low = middle;
    else high = middle;
  }
  return low;
}
const endOf = (line) => (field.starts[line + 1] ?? field.text.length + 1) - 1;

/** The place in the text that a line and a column stand for, both counted from 1. */
export function placeOf(line, column) {
  const at = Math.min(line, field.starts.length) - 1;
  return Math.min(field.starts[at] + column - 1, endOf(at));
}

/* Drawing */

function fit() {
  area.rows = field.starts.length;
  paper.style.setProperty("--digits", String(field.starts.length).length);
  const missing = area.scrollWidth - area.clientWidth;
  if (missing > 0) canvas.style.width = `${canvas.offsetWidth + missing + 200}px`;
  height = area.getBoundingClientRect().height / area.rows; // the exact one, because small differences add up over many lines
}

/** Measure everything again, for example after the window has changed. */
export function refit() {
  if (!paper.clientHeight) return; // it is closed
  const { scrollLeft } = paper;
  canvas.style.width = "";
  fit();
  paper.scrollLeft = scrollLeft;
  draw();
  followCaret();
}

/** One row for each line that has some of these parts in it. The text comes from attributes, so that searching in the page does not find it twice. */
function rowsOf(parts, className) {
  const { text, starts } = field, [first, end] = drawn, rows = new Map();
  const { selectionStart, selectionEnd } = area;
  for (const part of parts) {
    if (part.end <= starts[first] || part.start >= (starts[end] ?? Infinity)) continue;
    for (let line = lineAt(part.start); starts[line] < part.end; line++) {
      const row = rows.get(line) ?? { done: starts[line], pieces: [] };
      const from = Math.max(part.start, starts[line]), to = Math.min(part.end, endOf(line));
      const here = part.start === selectionStart && part.end === selectionEnd;
      row.pieces.push(h("i", { "data-text": text.slice(row.done, from) }), h("mark", { className: here ? `${className} current` : className, "data-text": text.slice(from, to) }));
      row.done = to;
      rows.set(line, row);
    }
  }
  return [...rows].map(([line, { pieces }]) => {
    const row = h("div", {}, pieces);
    row.style.top = `${line * height}px`;
    return row;
  });
}

/** Draw the line numbers and the marks around the part in view. */
export function draw() {
  const first = Math.max(Math.floor(paper.scrollTop / height) - SPARE, 0);
  const end = Math.min(Math.ceil((paper.scrollTop + paper.clientHeight) / height) + SPARE, field.starts.length);
  drawn = [first, end];
  numbers.dataset.lines = Array.from({ length: end - first }, (_, i) => first + i + 1).join("\n");
  numbers.style.top = `${first * height}px`;
  behind.replaceChildren(lineHere, ruler, ...rowsOf(field.marks, "trace"), ...rowsOf(field.found, "found"));
}

function drawIfNeeded() {
  const [first, end] = drawn, top = paper.scrollTop / height, bottom = top + paper.clientHeight / height;
  if ((first > 0 && top < first + SPARE / 4) || (end < field.starts.length && bottom > end - SPARE / 4)) draw();
}

/** Where the caret is: its line and column, both counted from 1. */
export function caret() {
  const at = area.selectionDirection === "backward" ? area.selectionStart : area.selectionEnd, line = lineAt(at);
  return { line: line + 1, column: at - field.starts[line] + 1 };
}

function followCaret() {
  const { line } = caret();
  lineHere.style.top = numberHere.style.top = `${(line - 1) * height}px`;
  numberHere.dataset.lines = line;
  listeners.moved();
}

function widthOf(text) {
  ruler.dataset.text = text;
  return ruler.getBoundingClientRect().width;
}

/** Select a part of the text and bring it into view. */
export function goTo(start, end = start, { focus = true } = {}) {
  if (focus) area.focus({ preventScroll: true });
  area.setSelectionRange(start, end);
  const line = lineAt(start), top = line * height, around = 3 * height;
  if (top < paper.scrollTop + around || top > paper.scrollTop + paper.clientHeight - 2 * around) paper.scrollTop = top - paper.clientHeight / 2.5;
  const before = field.starts[line], left = widthOf(field.text.slice(before, start)), right = widthOf(field.text.slice(before, Math.min(end, endOf(line)))) + around;
  const room = paper.clientWidth - numbers.parentElement.offsetWidth;
  if (right <= room) paper.scrollLeft = 0;
  else if (left < paper.scrollLeft || right > paper.scrollLeft + room) paper.scrollLeft = left - room / 3;
  draw();
  followCaret();
}

/* Typing */

function update(change) {
  field.text = area.value;
  field.starts = startsOf(field.text);
  listeners.typed(change);
  fit();
  draw();
  followCaret();
}

function onInput(event) {
  const change = changeOf(field.text, area.value, area.selectionEnd);
  if (!change.removed && !change.added) return;
  remember(change, inserting ? "" : event?.inputType, selected);
  update(change);
}

/** Take back the last step, or do it again. */
function travel(change) {
  if (!change) return;
  const { at, removed, added } = change;
  area.setRangeText(added, at, at + removed.length);
  area.setSelectionRange(...change.selected);
  update(change);
  goTo(...change.selected);
}

/** Put a text in the place of a part of it, so that it can be undone like anything that is typed. */
export function insert(text, start = area.selectionStart, end = area.selectionEnd) {
  const focused = document.activeElement;
  area.focus({ preventScroll: true });
  area.setSelectionRange(start, end);
  selected = [start, end];
  inserting = true;
  if (text.split("\n", LONG).length === LONG || !document.execCommand(text ? "insertText" : "delete", false, text)) {
    area.setRangeText(text, start, end, "end");
    onInput();
  }
  inserting = false;
  if (focused !== area) focused.focus({ preventScroll: true });
}

/** Move the selected lines to the right or to the left. False if there is nothing to move. */
function indent(back) {
  const { text } = field, { selectionStart: start, selectionEnd: end } = area;
  const several = text.slice(start, end).includes("\n");
  if (!back && !several) {
    insert(unit);
    return true;
  }
  const from = field.starts[lineAt(start)], to = endOf(lineAt(several && text[end - 1] === "\n" ? end - 1 : end));
  const step = new RegExp(`^(?:\t| {1,${unit === "\t" ? 4 : unit.length}})`);
  const lines = text.slice(from, to).split("\n");
  const moved = lines.map((line) => (back ? line.replace(step, "") : line && unit + line));
  const result = moved.join("\n");
  if (result === lines.join("\n")) return several;
  insert(result, from, to);
  if (several) area.setSelectionRange(from, from + result.length);
  else area.setSelectionRange(...[start, end].map((at) => Math.max(at + moved[0].length - lines[0].length, from)));
  return true;
}

function onKey(event) {
  if (event.isComposing || event.altKey) return;
  if (event.ctrlKey || event.metaKey) {
    const key = keyOf(event);
    if (key !== "z" && key !== "y") return;
    event.preventDefault();
    return travel(key === "y" || event.shiftKey ? redo() : undo());
  }
  if (event.key === "Tab" && indent(event.shiftKey)) event.preventDefault(); // with nothing to move, it goes to the button before the text
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    insert(`\n${field.text.slice(field.starts[lineAt(area.selectionStart)], area.selectionStart).match(/^[ \t]*/)[0]}`);
  }
}

/** Put the caret where someone clicks next to the text, or select the line of a number. */
function onPaper(event) {
  const around = paper.getBoundingClientRect(), { left, top } = area.getBoundingClientRect();
  if (event.button || event.target === area || event.clientX > around.left + paper.clientWidth || event.clientY > around.top + paper.clientHeight) return; // the last two are the scroll bars
  event.preventDefault();
  area.focus({ preventScroll: true });
  const line = Math.floor((event.clientY - top) / height);
  if (event.clientX < left && line >= 0 && line < field.starts.length) area.setSelectionRange(field.starts[line], field.starts[line + 1] ?? field.text.length);
  else area.setSelectionRange(field.text.length, field.text.length);
}

area.addEventListener("beforeinput", (event) => {
  selected = [area.selectionStart, area.selectionEnd];
  if (!/^history/.test(event.inputType)) return;
  event.preventDefault(); // it was chosen from a menu
  travel(event.inputType === "historyRedo" ? redo() : undo());
});
area.addEventListener("input", onInput);
area.addEventListener("keydown", onKey);
paper.addEventListener("mousedown", onPaper);
paper.addEventListener("scroll", drawIfNeeded, { passive: true });
document.addEventListener("selectionchange", () => { if (document.activeElement === area) followCaret(); });
document.fonts.addEventListener("loadingdone", refit); // the letters of another alphabet have a font of their own
new ResizeObserver(refit).observe(paper);
