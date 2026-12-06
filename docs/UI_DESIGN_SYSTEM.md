# AETHER interface design system (React app, `frontend/`)

**One identity, two appearances.** Light and Dark are the same application under different lighting: same layout, type, accent and
status hues. Only token values differ. All colours live in `frontend/src/styles/tokens.css`; no other stylesheet or component
contains a colour literal (`src/styles/no-literals.test.ts` fails if one appears).

## Theme architecture
* `<html data-theme="light|dark">` selects the token set. `index.html` runs a tiny inline script before first paint (no flash of
  the wrong theme); `src/lib/theme.ts` owns the state afterwards (single source of truth, `useTheme()` hook).
* Preference: Light, Dark or System, stored in `localStorage["aether-theme"]`; missing or invalid means System. System follows
  `prefers-color-scheme` live. Changes apply instantly, are mirrored across tabs and need no reload. If storage is blocked the
  choice still applies for the session. Control: Settings, Appearance.
* A test runs the exact inline script against `theme.ts` for every stored/system combination, so the two cannot drift.

## Tokens
| Group | Tokens | Light | Dark |
|---|---|---|---|
| Foundation | `--color-background / sidebar / surface / surface-secondary / surface-elevated` | #f3f1ec / #ebe8e1 / #faf9f6 / #efece6 / #fcfbf9 | #090909 / #0c0c0c / #151515 / #1b1b1b / #222222 |
| Borders | `--color-border`, `--color-border-subtle`, `--color-border-control` (inputs, outlined buttons, 3:1) | #d6d2c9 / #e4e1d9 / #8a867c | #303030 / #212121 / #717171 |
| Text | `--color-text-primary / secondary / muted / disabled / inverse` | #1e1d1a / #4f4c45 / #67635a / #a09c92 / #fbf9f4 | #f2f2f2 / #b0b0b0 / #8d8d8d / #5c5c5c / #121110 |
| Accent (bronze) | `--color-accent / hover / active / subtle / border / text`, `--color-focus` | #7e5f2e (deepened for light) | #b9996a (existing identity) |

Dark surfaces are neutral black and charcoal (no blue tint; asserted by a test). Light avoids pure white.

### Semantic status tokens
Each of `success`, `warning`, `error`, `info`, `neutral`, `running` has `--status-<name>-text | -bg | -border | -indicator`, tuned
separately per theme but always the same hue family: green, amber, red, blue, grey, blue (running).

| Status | Light text / tint | Dark text / tint |
|---|---|---|
| success | #17653a / #e3f3e9 | #6fd39b / #0f2a1c |
| warning | #7a4b00 / #fff1d0 | #f5b84b / #2e2108 |
| error | #a8201a / #fce8e6 | #ff8f85 / #331513 |
| info, running | #1a55ac / #e6effc | #86b8ff / #11233f |
| neutral | #4f4c45 / #ece9e3 | #b0b0b0 / #1b1b1b |

## Hybrid status presentation
`lib/format.ts` decides the meaning (status string to tone); `components/ui/Status.tsx` decides the form; CSS reads the
`--status-*` tokens through `.tone-*` classes. Unknown or missing statuses render a neutral grey label, never an alarm colour.

| Page | Variant | Form |
|---|---|---|
| Dashboard, Files, Execution, Settings | `dot` | 8 px dot + readable text, no pill |
| Orchestrator | `icon` | check-circle, clock, spinning loader, alert-circle, circle + text |
| Planning | `tonal` | soft tinted label with border |
| Approvals | `decision` | larger tinted label with icon; "Awaiting your decision" (amber, clock) is visibly different from Approved (green) and Rejected (red, cross) |
| History, event timelines | `text` | quiet text with a 6 px indicator |

Colour is never the only signal: every form carries the status word; icons are `aria-hidden`. Progress bars show only values
the API reports (nothing is invented). Animation (breathing dot, spinning loader, sweep) stops under `prefers-reduced-motion`.

## Accessibility and contrast (WCAG 2.2 AA)
* `src/styles/contrast.test.ts` computes ratios from `tokens.css` for both themes: text, secondary and muted at 4.5:1 or more on
  every surface; each status text 4.5:1 on its own tint, the page and surfaces; indicators and control borders 3:1; focus ring 3:1;
  inverse text on every accent state 4.5:1; hue ranges are asserted per status in both themes.
* `e2e/theme.spec.ts` measures the contrast of every visible text node as rendered (computed colour against the real backdrop) on
  all eight pages in both themes. It found one real bug during development (a class collision that coloured "Awaiting approval" with
  the 3.4:1 indicator colour instead of its text colour).
* Disabled text is exempt from WCAG but is kept weaker than active text (tested). Focus uses `--color-focus`, 2 px outline.

## Surface hierarchy (refinement phase)
Four steps, in both themes: **page** (`--bg`) < **card** (`--surface`, 1 px `--line-strong` border, 7 px radius) < **raised row,
hover, selected** (`--surface-2`) < **overlay** (`--surface-3`). The sidebar is `--bg-side`. Inputs and code sit in a recessed
well (`--bg-inset` = the page colour) inside a card. Every `<Panel>` is a card; flush panels give their rows a 20 px gutter and
list rows run edge to edge inside it, so separators and hover meet the card border (the earlier rows overhung the column by
12 px). Cards the user must act on get a status-coloured left bar: the dashboard "Needs you" banner and the undecided
approval (`.panel-decision`). Dashboard quick actions are bordered link cards, the summary is one four-cell card.

## Adding a component
Use only tokens: surfaces `var(--surface)`, `var(--surface-2)`; text `var(--text)`, `var(--text-2)`, `var(--text-3)`; borders
`var(--line)` (inside a card), `var(--line-strong)` (card edge) or `var(--line-control)` for controls; accent `var(--accent)` / `var(--accent-text)`; status via
`<StatusChip>` / `<ToneStatus>` or `tone-*` classes and `--s-text`, `--s-bg`, `--s-border`, `--s-ind`. Never write `#...` or
`rgb()`. If you need a new colour role, add it to both theme blocks in `tokens.css` and to the contrast test.

## Layout, type, motion (unchanged from the redesign)
Permanent 252 px sidebar above 980 px, tab row below it, no hamburger. Inter for the interface, a system serif for titles and
figures, JetBrains Mono for code. Sizes: meta 13, body 14.5. Page fade 260 ms; 140 ms transitions.

Screenshots (real runs, throw-away data), both themes at 1440, 1280, 820 and 390 px: `docs/screenshots/themes/`.
Regenerate: `AETHER_SCREENSHOTS=1 npm run e2e:isolated -- redesign-shots` in `frontend/`.
