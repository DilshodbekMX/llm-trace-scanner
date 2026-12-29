// Talking to the scanner, and remembering things between visits.

import { sentence } from "./dom.js";

export const meta = (name) => document.querySelector(`meta[name="${name}"]`).content;

export async function api(name, body = {}) {
  let response;
  try {
    response = await fetch(`/api/${name}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Token": meta("token") },
      body: JSON.stringify(body),
    });
  } catch {
    throw new Error("The scanner is not running any more. Start it again in the terminal, then reload this page.");
  }
  if (!response.ok) throw new Error(sentence((await response.json()).error));
  return response;
}
export const ask = async (name, body) => (await api(name, body)).json();

export const store = {
  get(key, fallback) {
    try {
      return JSON.parse(localStorage.getItem(`llmscan.${key}`)) ?? fallback;
    } catch {
      return fallback;
    }
  },
  set(key, value) {
    try {
      localStorage.setItem(`llmscan.${key}`, JSON.stringify(value));
    } catch { /* private window: nothing is remembered */ }
  },
};
