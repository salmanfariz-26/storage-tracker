# Storage Tracker design: "Disk platter"

The visual system for `static/`. Keep new screens inside it. Chosen on 2026-12-21
from three directions (Archive cabinet, Reservoir, Disk platter).

## 1. Theme and mood

A tool for one question: what is filling this folder? The folder map is drawn as a
hard-disk platter. The open folder is the spindle in the middle; its folders are sectors
on the inner track; their folders are on the outer track, inside the same slice.
Angle is size. Graphite on light silver, precise and calm.

## 2. Colour (token, value, job)

| Token | Light | Dark | Job |
|---|---|---|---|
| `--floor` | #ECEEEF | #181B1E | page (silver) |
| `--slab` | #F7F8F8 | #202428 | panels, spindle |
| `--ink` / `--ink-2` / `--ink-3` | #1D2124 / #464D54 / #5B636B | #E8EAEC / #B0B7BD / #8F979F | text, strongest to quietest |
| `--wall` | #23272B | #E6E8EA | primary button, disk gauge |
| `--t1`, `--t1b` | #2B3035, #363C42 | #59616A, #646D76 | inner-track sectors (alternating) |
| `--t2`, `--t2b` | #C8CDD2, #D3D7DB | #2D3237, #343A40 | outer-track sectors |
| `--tm` | #9AA1A8 | #454B51 | loose files, small folders |
| `--accent` | #0B6BB0 | #62B4EE | signal blue: focus, selection, read head, history line |
| `--tape`, `--tape-bg` | #C99212, #ECD9A6 | #D29A14, #4A3C18 | rebuildable hatch, and nothing else |
| `--red` | #C0261B | #F08578 | a problem, and nothing else |

The kind colours (`--k-*`) keep the validated palette, with patterns on the neutral
kinds so colour is never the only cue. The theme-preview colours are tokens too
(`--pv-*`), because each preview shows its own theme.

## 3. Type

- Display: Futura (macOS), falling back to Century Gothic, Avenir Next, system-ui.
  Used for titles, the brand, the disk figure, the spindle readout and the hovered name.
- Everything else: system-ui with tabular figures.
- No web fonts. Scale from 12 to 35px; the start title grows to 48px.

## 4. Components

- Sector: an SVG path. Inner-track sectors are buttons (Tab, then Enter or Space opens);
  outer-track sectors open on click, and keyboards reach them through the inner one.
  Hover tints toward signal blue; focus draws a signal-blue edge. Labels appear only
  where they fit, at a fixed screen size.
- Spindle readout: the open folder's name and total, or the sector you point at.
- Disk gauge (sidebar): a ring filled clockwise; red when under 10% is free.
- Buttons: 6px radius. Primary is graphite; disabled is a recessed grey, not a fade.
- Receipt, command menu, theme picker, tabs, rows: unchanged in behaviour.

## 5. Layout

Sidebar 288px, then the main column. The platter (square, up to 620px) sits beside its
readout and legend; under 1100px the readout moves below. Start screen: text and
suggestions on the left; the tracked-folders platter and the key on the right.

## 6. Depth

Flat. The only shadow is on the command menu, which floats. The platter rim is a
filled circle, not a shadow.

## 7. Do and don't

- Do keep the Contents tab as the table version of the platter.
- Do keep hatching for rebuildable and red for problems only.
- Do set styles from scripts through the CSSOM only: the page's CSP blocks style
  attributes written as text.
- Don't reintroduce pills, indigo, or the rounded-card kit.
- Don't add motion that answers no question.

## 8. Responsive

Checked at 1440, 716 and 390px wide in light and dark, with no horizontal overflow.
On phones the open folder comes first, with "Folders and sections" at the top, and
the platter fills the width.

## 9. Motion

| Motion | Answers |
|---|---|
| Read head sweeping the empty platter while scanning | Is it still working? |
| Platter spins up once when a newly scanned folder appears | This is new |
| Opening a sector: the new view grows out of where the sector was | Where did I go? |
| Rolling digits, printed receipt, cmd-K pop, theme crossfade (kept) | What changed? |

With reduced motion on, none of it plays. Test every change with synthetic data only.
