// The steps that can be undone in the editor. The browser has its own, but needs minutes to put thousands of lines
// into a text field in a way that it can undo, for example after replacing something in a whole file.

const STEPS = 1000; // that are remembered
const PAUSE = 2000; // ms after which something typed is a step of its own
const TYPING = new Set(["insertText", "insertCompositionText", "deleteContentBackward", "deleteContentForward"]);

let done = [], undone = [];

export function forget() {
  [done, undone] = [[], []];
}

/** What a change did: where it starts, what was there before and what is there now. The caret is where it ends. */
export function changeOf(before, after, caret) {
  const most = Math.min(before.length, after.length), behind = Math.min(most, after.length - caret);
  let same = 0, at = 0;
  while (same < behind && before.charCodeAt(before.length - 1 - same) === after.charCodeAt(after.length - 1 - same)) same++;
  while (at < most - same && before.charCodeAt(at) === after.charCodeAt(at)) at++;
  return { at, removed: before.slice(at, before.length - same), added: after.slice(at, after.length - same) };
}

/** Add what was typed to the last step, if it goes on from there. */
function goesOn(last, { at, removed, added }) {
  if (/\s$/.test(last.added) && /^\S/.test(added)) return false; // a new word
  const end = at + removed.length, from = at - last.at;
  if (from >= 0 && end <= last.at + last.added.length) last.added = last.added.slice(0, from) + added + last.added.slice(end - last.at);
  else if (!added && !last.added && end === last.at) Object.assign(last, { at, removed: removed + last.removed });
  else if (!added && !last.added && at === last.at) last.removed += removed;
  else return false;
  return true;
}

/** Remember a change of some kind, and what was selected before it. */
export function remember(change, kind, selected) {
  const last = done.at(-1), time = Date.now();
  undone = [];
  if (last && TYPING.has(kind) && kind === last.kind && time - last.time < PAUSE && goesOn(last, change)) last.time = time;
  else done.push({ ...change, kind, selected, time });
  if (done.length > STEPS) done.shift();
}

/** The change that takes back the last step, and what to select after it. Undefined if there is none. */
export function undo() {
  const step = done.pop();
  if (!step) return undefined;
  undone.push(step);
  return { at: step.at, removed: step.added, added: step.removed, selected: step.selected };
}

/** The change that does a step again. */
export function redo() {
  const step = undone.pop();
  if (!step) return undefined;
  done.push({ ...step, time: 0 }); // what is typed next is not a part of it
  const end = step.at + step.added.length;
  return { at: step.at, removed: step.removed, added: step.added, selected: [end, end] };
}
