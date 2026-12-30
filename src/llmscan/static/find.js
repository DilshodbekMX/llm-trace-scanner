// Finding and replacing in the text of the editor.

import { $, amount } from "./dom.js";
import { area, draw, field, goTo, insert } from "./field.js";

const bar = $("find"), what = $("find-what"), instead = $("find-with"), exact = $("find-exact");

let replaced = 0; // how many places were replaced at once, until something else is looked for

/** Which of the places that were found is selected. */
function placeHere() {
  const { selectionStart, selectionEnd } = area; // asked for once, because it takes long in a large file
  return field.found.findIndex(({ start, end }) => start === selectionStart && end === selectionEnd);
}

/** Look for the text again, because it or the field has changed. */
export function search() {
  const wanted = bar.hidden ? "" : what.value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  field.found = wanted ? Array.from(field.text.matchAll(new RegExp(wanted, exact.checked ? "g" : "gi")), (m) => ({ start: m.index, end: m.index + m[0].length })) : [];
  replaced = 0;
}

export function showCount() {
  const { found } = field, here = placeHere();
  $("find-count").textContent = replaced ? `${amount(replaced)} replaced` : !what.value ? "" : !found.length ? "Nothing found"
    : here < 0 ? `${amount(found.length)} found` : `${amount(here + 1)} of ${amount(found.length)}`;
  for (const id of ["find-before", "find-next", "find-replace", "find-all"]) $(id).disabled = !found.length;
}

function show(place) {
  if (place) goTo(place.start, place.end, { focus: false });
  else draw();
  showCount();
}

/** Go to the next place that was found, or back with -1. After the last one comes the first. */
function go(by) {
  const { found } = field, { selectionStart, selectionEnd } = area, from = placeHere() < 0 ? selectionStart : selectionEnd;
  show(by > 0 ? found.find(({ start }) => start >= from) ?? found[0] : found.findLast(({ start }) => start < selectionStart) ?? found.at(-1));
}

function searchFromHere() {
  search();
  const from = area.selectionStart;
  show(field.found.find(({ start }) => start >= from) ?? field.found[0]);
}

function replaceOne() {
  if (placeHere() >= 0) insert(instead.value);
  go(1);
  if (!field.found.length) what.focus();
}

/** Replace everything that was found, in one step that can be undone. */
function replaceAll() {
  const { found, text } = field;
  let result = "", at = found[0].start;
  for (const { start, end } of found) {
    result += text.slice(at, start) + instead.value;
    at = end;
  }
  insert(result, found[0].start, at);
  replaced = found.length;
  showCount();
  area.focus({ preventScroll: true });
}

export function openFind() {
  const selected = field.text.slice(area.selectionStart, area.selectionEnd);
  bar.hidden = false;
  if (selected && !selected.includes("\n")) what.value = selected;
  search();
  draw();
  showCount();
  what.focus();
  what.select();
}

export function closeFind() {
  bar.hidden = true;
  search();
  draw();
  area.focus({ preventScroll: true });
}
export const isFinding = () => !bar.hidden;

bar.addEventListener("submit", (event) => event.preventDefault());
bar.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.isComposing || !event.target.matches("input:not([type=checkbox])")) return;
  event.preventDefault();
  if (event.target === what) go(event.shiftKey ? -1 : 1);
  else replaceOne();
});
what.addEventListener("input", searchFromHere);
exact.addEventListener("change", searchFromHere);
$("find-before").addEventListener("click", () => go(-1));
$("find-next").addEventListener("click", () => go(1));
$("find-replace").addEventListener("click", replaceOne);
$("find-all").addEventListener("click", replaceAll);
$("find-close").addEventListener("click", closeFind);
