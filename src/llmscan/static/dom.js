// Building the page. What comes from the server goes in as text, never as HTML.

export const $ = (id) => document.getElementById(id);

const numbers = new Intl.NumberFormat("en");
export const amount = (count) => numbers.format(count);
export const plural = (count, word, words = `${word}s`) => `${amount(count)} ${count === 1 ? word : words}`;
export const sentence = (text) => text.charAt(0).toUpperCase() + text.slice(1) + (/[.!?]$/.test(text) ? "" : ".");
export const clock = (seconds) => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;
export const date = (time) => new Date(time).toLocaleString("en", { dateStyle: "medium", timeStyle: "short" });

export function h(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key in node && key !== "list") node[key] = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat(Infinity).filter((child) => child !== null && child !== undefined && child !== false));
  return node;
}

export function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", `#i-${name}`);
  svg.setAttribute("aria-hidden", "true");
  svg.append(use);
  return svg;
}

export const iconButton = (name, title, onclick, props = {}) => h("button", { type: "button", className: "icon", title, ariaLabel: title, onclick, ...props }, icon(name));
export const copyButton = (title, text) => iconButton("copy", title, async (event) => {
  const button = event.currentTarget;
  try {
    await navigator.clipboard.writeText(text());
    button.replaceChildren(icon("check"));
    setTimeout(() => button.replaceChildren(icon("copy")), 1500);
  } catch {
    complain(new Error("The browser did not allow copying."));
  }
});
export const plainButton = (text, onclick) => h("button", { type: "button", className: "plain-button", onclick }, text);

/** The key of a shortcut, also when the keyboard is set to another alphabet. */
export const keyOf = ({ key, code }) => (key > "~" && code.startsWith("Key") ? code.slice(3) : key).toLowerCase();

/** Change what is in a container. What stays is not touched, and someone who uses the keyboard does not lose the place. */
export function fill(container, content) {
  const nodes = content.map((one) => (typeof one === "string" ? document.createTextNode(one) : one)), wanted = new Set(nodes);
  const key = container.contains(document.activeElement) && document.activeElement.dataset.key;
  for (const node of [...container.childNodes]) if (!wanted.has(node)) node.remove();
  let at = container.firstChild;
  for (const node of nodes) {
    if (node === at) at = at.nextSibling;
    else container.insertBefore(node, at);
  }
  if (key && !container.contains(document.activeElement)) [...container.querySelectorAll("[data-key]")].find((node) => node.dataset.key === key)?.focus({ preventScroll: true });
}

const kept = new Map();
/** The nodes of a list, one for each key. As long as a key is in the list its node stays the same: a click is not lost when a scan finds more, and bars grow. */
export function keep(list, keys, make) {
  const before = kept.get(list) ?? new Map();
  const now = new Map(keys.map((key) => [key, before.get(key) ?? make(key)]));
  kept.set(list, now);
  return [...now.values()];
}

export const nameOf = (path) => path.replace(/\/$/, "").split("/").pop() || path;

/** A path with its last part standing out, and what a result is about marked in it. */
export function pathParts(path, parts) {
  const at = path.replace(/\/$/, "").lastIndexOf("/") + 1;
  return [h("span", {}, path.slice(0, at)), h("b", {}, marked(path.slice(at), parts))];
}

/** A text in three pieces: what comes before a part of it, that part, and the rest. */
export function split(text, [start, end]) {
  const letters = [...text]; // the server counts whole characters
  return [letters.slice(0, start), letters.slice(start, end), letters.slice(end)].map((piece) => piece.join(""));
}

/** A text with some parts of it marked, given in order. */
export function marked(text, parts = []) {
  let rest = text, at = 0;
  const pieces = parts.map(([start, end]) => {
    const [before, middle, after] = split(rest, [start - at, end - at]);
    [rest, at] = [after, end];
    return [before, h("mark", {}, middle)];
  });
  return [pieces, rest];
}

/* Messages, on whichever page is open */

const notices = () => document.querySelector("dialog[open] .notices") ?? [...document.querySelectorAll("main .notices")].find((node) => node.closest("[hidden]") === null);

export function notice(text, { bad = false, list = [], actions = [] } = {}) {
  const node = h("div", { className: bad ? "notice bad" : "notice" },
    icon(bad ? "alert" : "check"),
    h("div", {}, text, list.length ? h("ul", {}, list.map((item) => h("li", {}, item))) : null),
    actions.map(({ label, run }) => h("button", { type: "button", onclick: (event) => { event.target.disabled = true; run(); } }, label)),
    iconButton("close", "Close", () => node.remove()));
  notices().replaceChildren(node);
  return node;
}
export const complain = (error) => { notice(error.message, { bad: true }); };
export const quiet = () => { for (const node of document.querySelectorAll(".notices")) node.replaceChildren(); };
