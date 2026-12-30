// Talking to the scanner, and remembering things between visits.

import { sentence } from "./dom.js";

export const meta = (name) => document.querySelector(`meta[name="${name}"]`).content;

export async function api(name, body = {}, signal = undefined) {
  let response;
  try {
    response = await fetch(`/api/${name}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Token": meta("token") },
      body: JSON.stringify(body),
      signal,
    });
  } catch {
    throw new Error("The scanner is not running any more. Start it again in the terminal, then reload this page.");
  }
  if (response.status === 404) throw new Error("The scanner that is running is older than this page. Start it again in the terminal, then reload this page.");
  if (!response.ok) throw new Error(sentence((await response.json()).error));
  return response;
}
export const ask = async (name, body) => (await api(name, body)).json();

/** A part of the page that is not needed at once. */
export async function load(module) {
  try {
    return await import(module);
  } catch {
    throw new Error("This part of the page could not be loaded. Start the scanner again in the terminal, then reload this page.");
  }
}

const remembering = (place) => ({
  get(key, fallback) {
    try {
      return JSON.parse(place().getItem(`llmscan.${key}`)) ?? fallback;
    } catch {
      return fallback;
    }
  },
  set(key, value) {
    try {
      place().setItem(`llmscan.${key}`, JSON.stringify(value));
    } catch { /* private window: nothing is remembered */ }
  },
});
export const store = remembering(() => localStorage);
export const tab = remembering(() => sessionStorage); // only until this tab is closed, also when it is loaded again
