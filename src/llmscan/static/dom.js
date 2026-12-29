// Building the page. What comes from the server goes in as text, never as HTML.

export const $ = (id) => document.getElementById(id);

const numbers = new Intl.NumberFormat("en");
export const amount = (count) => numbers.format(count);
export const plural = (count, word, words = `${word}s`) => `${amount(count)} ${count === 1 ? word : words}`;
export const sentence = (text) => text.charAt(0).toUpperCase() + text.slice(1) + (/[.!?]$/.test(text) ? "" : ".");
export const clock = (seconds) => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;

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

/** Replace what is in a container, without losing the place of someone who uses the keyboard. */
export function fill(container, nodes) {
  const key = container.contains(document.activeElement) && document.activeElement.dataset.key;
  container.replaceChildren(...nodes);
  if (key) [...container.querySelectorAll("[data-key]")].find((node) => node.dataset.key === key)?.focus({ preventScroll: true });
}

export const nameOf = (path) => path.replace(/\/$/, "").split("/").pop() || path;

/** A path with its last part standing out. */
export function pathParts(path) {
  const at = path.replace(/\/$/, "").lastIndexOf("/") + 1;
  return [h("span", {}, path.slice(0, at)), h("b", {}, path.slice(at))];
}

/** A text in three pieces: what comes before a part of it, that part, and the rest. */
export function split(text, [start, end]) {
  const letters = [...text]; // the server counts whole characters
  return [letters.slice(0, start), letters.slice(start, end), letters.slice(end)].map((piece) => piece.join(""));
}

/** A text with one part of it marked. */
export function marked(text, part) {
  if (!part) return text;
  const [before, middle, after] = split(text, part);
  return [before, h("mark", {}, middle), after];
}

/* Messages, on whichever page is open */

const notices = () => [...document.querySelectorAll(".notices")].find((node) => node.closest("[hidden]") === null);

export function notice(text, { bad = false, list = [], action = null } = {}) {
  const node = h("div", { className: bad ? "notice bad" : "notice" },
    icon(bad ? "alert" : "check"),
    h("div", {}, text, list.length ? h("ul", {}, list.map((item) => h("li", {}, item))) : null),
    action && h("button", { type: "button", onclick: (event) => { event.target.disabled = true; action.run(); } }, action.label),
    iconButton("close", "Close", () => node.remove()));
  notices().replaceChildren(node);
}
export const complain = (error) => notice(error.message, { bad: true });
export const quiet = () => { for (const node of document.querySelectorAll(".notices")) node.replaceChildren(); };
