"use strict";

/* Theme: System, Light or Dark. Loaded in <head> so the first paint is already right.
   The choice is remembered in this browser only (localStorage); nothing leaves the Mac. */

(() => {
  const KEY = "storage-tracker-theme";
  const root = document.documentElement;
  const dark = window.matchMedia("(prefers-color-scheme: dark)");
  const still = window.matchMedia("(prefers-reduced-motion: reduce)");
  let choice = "system";
  try { choice = localStorage.getItem(KEY) || "system"; } catch { /* storage blocked: follow the system */ }
  if (!["system", "light", "dark"].includes(choice)) choice = "system";

  const apply = () => { root.dataset.theme = choice === "system" ? (dark.matches ? "dark" : "light") : choice; };
  apply();
  dark.addEventListener("change", () => { if (choice === "system") apply(); });

  window.Theme = {
    get: () => choice,
    set(next) {
      if (next === choice) return;
      choice = next;
      try { localStorage.setItem(KEY, next); } catch { /* not remembered, still applied */ }
      if (still.matches || !document.startViewTransition) { apply(); return; }
      // crossfade the whole page instead of snapping every colour at once
      root.classList.add("theming");
      document.startViewTransition(apply).finished.finally(() => root.classList.remove("theming"));
    },
  };
})();
