"use strict";

/* Motion for Storage Tracker. Plain JS, no libraries.
   A tool loads straight into its task, so nothing plays on arrival. Motion only
   answers a change the user made:
   - sliding markers:    where am I now? (rail, File types / Folder map switch, tabs)
   - view transitions:   which screen did I move to?
   With reduced motion on, all of it is skipped and the page is static and complete. */

const Motion = (() => {
  const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
  const reduced = () => mq.matches;

  /* ---- sliding markers ------------------------------------------------------
     A marker element lives inside a positioned container. It remembers where it
     was (by key), so a re-render can start it there and spring it to the new spot. */
  const lastPos = new Map();

  function placeMark(container, target, key) {
    if (!container) return;
    let mark = container.querySelector(":scope > .mark");
    if (!target) { if (mark) mark.hidden = true; return; }
    if (!mark) {
      mark = document.createElement("span");
      mark.className = "mark";
      mark.setAttribute("aria-hidden", "true");
      container.prepend(mark);
    }
    mark.hidden = false;
    const c = container.getBoundingClientRect();
    const t = target.getBoundingClientRect();
    const pos = {
      // absolute positions start inside the border, so measure from there
      x: t.left - c.left - container.clientLeft + container.scrollLeft,
      y: t.top - c.top - container.clientTop + container.scrollTop,
      w: t.width,
      h: t.height,
    };
    const prev = lastPos.get(key);
    const apply = (p) => {
      mark.style.transform = `translate(${p.x}px, ${p.y}px)`;
      mark.style.width = `${p.w}px`;
      mark.style.height = `${p.h}px`;
    };
    if (prev && !reduced() && (prev.x !== pos.x || prev.y !== pos.y || prev.w !== pos.w)) {
      mark.classList.remove("moving");
      apply(prev);
      mark.getBoundingClientRect();
      mark.classList.add("moving");
    }
    apply(pos);
    lastPos.set(key, pos);
  }

  /* ---- view transitions between screens ------------------------------------
     Markers that slide (rail, switch, tabs) wait until the transition is over,
     otherwise they'd jump when the transition's snapshot is lifted. */
  let pending = false, active = null;
  const queue = [];
  function transition(update) {
    if (pending) return false;               // the pending one renders the latest state
    if (reduced() || !document.startViewTransition) { update(); return true; }
    pending = true;
    const t = document.startViewTransition(() => { pending = false; update(); });
    active = t;
    t.finished.finally(() => {
      if (active === t) active = null;
      queue.splice(0).forEach((fn) => fn());
    });
    return true;
  }
  const isPending = () => pending;
  const afterTransition = (fn) => (active ? queue.push(fn) : fn());

  /* ---- rolling digits -------------------------------------------------------
     A number that changed rolls to its new value, character by character, so the
     eye sees which digits moved. The key ties a number across re-renders
     (the disk's free space, a folder's size while scanning and after). A number
     seen for the first time is just shown. */
  const lastText = new Map();
  function slot(text, key) {
    const prev = lastText.get(key);
    lastText.set(key, text);
    const el = document.createElement("span");
    el.className = "slot";
    if (prev === undefined || prev === text || reduced()) { el.textContent = text; return el; }
    const said = document.createElement("span");   // screen readers get the plain value
    said.className = "visually-hidden";
    said.textContent = text;
    el.append(said);
    // align from the right so units stay put and digits line up by place
    const n = Math.max(prev.length, text.length);
    const a = prev.padStart(n, " "), b = text.padStart(n, " ");
    let step = 0;
    for (let i = 0; i < n; i++) {
      if (b[i] === " " && a[i] === " ") continue;
      const c = document.createElement("span");
      c.className = "slot-c";
      c.setAttribute("aria-hidden", "true");
      const nu = document.createElement("span");
      nu.className = "slot-new";
      nu.textContent = b[i] === " " ? "" : b[i];
      c.append(nu);
      if (a[i] !== b[i]) {
        const old = document.createElement("span");
        old.className = "slot-old";
        old.textContent = a[i] === " " ? "" : a[i];
        c.prepend(old);
        c.classList.add("roll");
        c.style.setProperty("--d", `${Math.min(step++, 8) * 28}ms`);
      }
      el.append(c);
    }
    return el;
  }

  return { reduced, placeMark, transition, isPending, afterTransition, slot };
})();
