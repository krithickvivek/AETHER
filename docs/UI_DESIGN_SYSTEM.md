# AETHER interface design system (React app, `frontend/`)

**Direction.** A graphite and warm-neutral engineering console. One restrained champagne-bronze accent; no purple, no gradients
(except a scroll-fade mask on the narrow-screen tab row), no glow. Sections are separated by hairlines rather than boxed in cards.
All colours, type and spacing live in `frontend/src/styles/tokens.css`; components use only those tokens.

| Token | Value | Use |
|---|---|---|
| `--bg` / `--bg-side` / `--surface` | #151514 / #0f0f0e / #1b1b19 | page / sidebar / hover and raised |
| `--text` / `--text-2` / `--text-3` | #ece7dd / #b0aa9e / #8d877b | ivory body / secondary / metadata (all above WCAG AA on `--bg`) |
| `--accent` / `--accent-text` | #b9996a / #d6bb8c | primary action, active navigation, focus |
| `--done` / `--wait` / `--fail` | #86b595 / #d29a4a / #cf726b | muted green / amber / red; always paired with a word, never colour alone |

**Type.** Inter (already in the project) for the interface; a system serif stack (`Iowan Old Style`, Palatino, Georgia) for page
titles, section empty-states and the large summary figures; JetBrains Mono for code and paths. No font was added. Sizes: meta 13,
body 14.5, section 17, page title 30 (26 on narrow screens), figures 42. Minimum text size is 12 (uppercase labels).

**Layout.** Permanent 252 px sidebar on screens wider than 980 px. There is **no hamburger and no drawer at any width**: below
980 px the same links become an always-visible row of tabs under the brand (the current tab is scrolled into view, the right edge
fades to show it scrolls). Content max width 1280.

**Motion.** Page fade-in (260 ms) when the section changes, 140 ms colour transitions, a slow "working" dot, a sweeping bar for the
active progress step, dialog and toast entrance. All disabled under `prefers-reduced-motion`.

**Dashboard (all values come from the API; nothing is hard-coded).** Activity line (working / needs you / idle, from saved history
and this session's jobs), four run counts, quick links, recent runs, the agents of the most relevant run (Manager, Planner,
Approval, Developer from the run's events), system status (API, storage, planner, code model) and this session's jobs.

Screenshots from real runs (fake model, throw-away data): `docs/screenshots/redesign/`. Regenerate with
`AETHER_SCREENSHOTS=1 npm run e2e:isolated` in `frontend/`.
