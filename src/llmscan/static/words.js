// The words that are only reported, and what takes their place when the user has them cleaned.

import { amount, h, icon, plural } from "./dom.js";

const ROWS = 100; // words with a field of their own

/**
 * A table of these words, with a field for each. What the user enters goes into "put": other words, nothing to remove
 * them, or null for those that stay as they are. After that, "changed" is told.
 */
export function wordTable(words, put, changed) {
  const rows = [], rest = words.slice(ROWS);

  function add(texts, name, where) {
    const before = put[texts[0]], shown = texts.length > 1 ? `the ${amount(texts.length)} others` : `\u201c${texts[0]}\u201d`;
    const tick = h("input", { type: "checkbox", checked: before !== null, ariaLabel: `Change ${shown}`, onchange: () => { take(); changed(); } });
    const by = h("input", { className: "mono", value: before ?? "", ariaLabel: `What takes the place of ${shown}`, autocomplete: "off", spellcheck: false, oninput: () => { take(); changed(); } });
    function take() {
      for (const text of texts) put[text] = tick.checked ? by.value.trim() : null;
      showState();
      showAll();
    }
    function showState() {
      by.disabled = !tick.checked;
      by.placeholder = tick.checked ? "Nothing, only remove it" : "Stays as it is";
    }
    showState();
    rows.push({ tick, by, take, node: h("li", {}, h("label", {}, tick, h("span", {}, name)), h("span", { className: "note" }, where), icon("arrow"), by) });
  }

  for (const [text, places, files] of words.slice(0, ROWS)) add([text], h("mark", { className: "mono" }, text), `${plural(places, "place")} in ${plural(files, "file")}`);
  if (rest.length) add(rest.map(([text]) => text), `${amount(rest.length)} others, all in the same way`, plural(rest.reduce((sum, [, places]) => sum + places, 0), "place"));

  const all = h("input", { type: "checkbox", ariaLabel: "Change all of them", onchange: () => {
    for (const { tick, take } of rows) {
      tick.checked = all.checked;
      take();
    }
    changed();
  } });
  const same = h("input", { className: "mono", placeholder: "The same for all", ariaLabel: "What takes the place of all of them", autocomplete: "off", spellcheck: false, oninput: () => {
    for (const { tick, by, take } of rows) {
      if (!tick.checked) continue;
      by.value = same.value;
      take();
    }
    changed();
  } });
  function showAll() {
    const ticked = rows.filter(({ tick }) => tick.checked).length;
    all.checked = ticked > 0;
    all.indeterminate = ticked > 0 && ticked < rows.length;
    same.disabled = !ticked;
  }
  showAll();

  return h("section", { className: "wide words", ariaLabel: "Words that are only reported" },
    h("h3", {}, icon("see"), "Words that are only reported", h("b", {}, amount(words.length))),
    h("p", { className: "note" }, "Leave a field empty to remove the words. Untick what should stay as it is."),
    h("ul", {}, rows.length > 1 && h("li", { className: "same" }, h("label", {}, all, "All of them"), icon("arrow"), same), rows.map(({ node }) => node)));
}
