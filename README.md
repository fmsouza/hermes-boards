# Hermes Boards

Generic dashboard **boards** for Hermes. One plugin renders any number of boards;
each board is a JSON file — no code. Every board gets a rail row, a page in Hermes
Desktop and the Webapp, and a ⌘K command. There is also a `Boards` index page.

## What a board is

Drop `<id>.json` into `<hermes home>/boards/` (default `~/.hermes/boards/`; on a
named profile its own `boards/` wins and the default home's boards are read too).
The plugin discovers boards on load:

- `Boards` rail row → `/boards` lists every board as a card (and shows the folders).
- Each board → its own rail row at `/boards/<id>` with its title and codicon.
- ⌘K: "Open Boards" / "Open board: <title>".

New to an instance? Add files, then ⌘K → **Reload desktop plugins** (or restart
the gateway for the backend to see new files it caches — boards are re-read on
every `/boards` and `/run` call, so only the nav rows need the reload).

## Install

```bash
hermes plugins install https://github.com/fmsouza/hermes-boards --enable --yes-deps
# then make the desktop half a STANDALONE plugin so Desktop + Webapp load Boards by default:
./scripts/install_desktop_half.sh          # ~/.hermes; pass another home or set HERMES_HOME
```

`install_desktop_half.sh` writes `~/.hermes/desktop-plugins/boards/plugin.js` (copy of
`desktop/plugin.js` with a one-line header comment) and removes
`.hermes-package.json`. That matters: reconcile copies a unified package's desktop
half with a `.hermes-package.json` marker, and Hermes Desktop / the Webapp read that
marker as **opt-in** (`defaultEnabled: false`) — Boards would show up in Settings →
Plugins switched off, so boards are invisible in the Webapp until each browser turns
it on. A standalone copy (no marker, byte-different from the package half so reconcile
does not re-stamp it) loads by default on first open. Re-run the script after every
`hermes plugins update boards`.

Repo: <https://github.com/fmsouza/hermes-boards> (issues/PRs welcome). Updating an
installed copy: `hermes plugins update boards`, then re-run
`scripts/install_desktop_half.sh`.

A remote Desktop app loads `plugin.js` from its own machine's
`~/.hermes/desktop-plugins/boards/` — copy the same standalone file there (e.g. fetch
it from the repo's `desktop/plugin.js` and keep a different first line). See the
`hermes-agent` skill for the full install/remount notes.

## Board JSON

Top-level fields:

| field | meaning |
| --- | --- |
| `id` | board id (defaults to the file name) — used in the route `/boards/<id>` |
| `title`, `description` | header text |
| `icon` | a codicon name for the rail row (default `dashboard`) |
| `order` | rail ordering number (default 100) |
| `refreshSeconds` | poll interval / cache TTL (min 5, default 60) |
| `sources` | named data sources (see below) |
| `stats` | cards across the top: `{label, source?, path?, value?, hint?, hintSource?, hintPath?}` |
| `sections` | cards below: `{title, type, source, …}` |

### Sources

Every source is resolved by the plugin backend and cached for `refreshSeconds`.
Strings may use `${ENV_VAR}` (missing variable → empty string), `~` expands.

| `type` | config | data |
| --- | --- | --- |
| `probe` | `{url, name?, headers?}` or `{items: [{name, url, headers?} …]}` | `{ok, status, ms, url, name}` (or an array for `items`) |
| `http_json` | `{url, headers?, method?, body?, timeout?}` | the parsed JSON (2xx only; HTTP errors become `ok:false`) |
| `http_text` | `{url, headers?, timeout?}` | `{text, status}` |
| `file` | `{path}` or `{glob}`, optional `mode: "json"` | `{path, text}`; with JSON files also `json` |
| `command` | `{command, cwd?, timeout?}` | `{text, exit}` (non-zero → `ok:false` + `error`) |

Example `sources`:

```json
{
  "sites":  {"type": "probe", "items": [
      {"name": "Site", "url": "https://portavia.app"},
      {"name": "App",  "url": "https://my.portavia.app"}]},
  "api":    {"type": "http_json", "url": "https://api.example.com/stats",
             "headers": {"Authorization": "Bearer ${API_TOKEN}"}},
  "report": {"type": "file", "glob": "~/.hermes/profiles/portavia/workspace/reports/*.md"},
  "disk":   {"type": "command", "command": "df -h / | tail -1", "timeout": 5}
}
```

### Stats

```json
"stats": [
  {"label": "Up", "source": "sites", "path": "0.ok",
   "hintSource": "sites", "hintPath": "0.status"},
  {"label": "Open issues", "source": "api", "path": "open_issues", "hint": "on the tracker"},
  {"label": "Static", "value": "v1.2"}
]
```

`path` is a dot path into the source data (`a.b.0.c`).

### Sections

```json
{"title": "Sites", "type": "probes", "source": "sites"}

{"title": "Issues", "type": "list", "source": "api", "path": "issues", "limit": 12,
 "item": {"title": "title", "subtitle": ["number", "state"], "meta": "updated_at",
          "badge": "status", "url": "url"}}

{"title": "VMs", "type": "table", "source": "api", "path": "vms", "wide": true,
 "columns": [{"key": "name", "label": "VM"}, {"key": "state", "label": "State"}]}

{"title": "Latest report", "type": "markdown", "source": "report",
 "path": "text", "maxHeight": 320, "maxChars": 12000}

{"title": "Links", "type": "links", "items": [
  {"label": "Gitea", "url": "https://gitea.gaialab.space"}]}
```

- `probes` renders a status strip (needs a `probe` source or array of probe objects).
- `list` renders rows from an array; `item` maps field paths; `url` makes rows clickable
  (opens externally); `badge` shows a small tag.
- `cards` renders a responsive card grid (~3 across) from rows carrying `title`,
  optional `subtitle`, `badge`, `tone`, `pct` (big % + progress bar), `metrics`
  (`[[label, value], …]`), `spark` (`[{label, value}…]` sparkline) and `spark_label`;
  `item.detail` opens the detail modal on click.
- `table` renders columns from `columns[].key` paths.
- `markdown` shows plain text (from `source`+`path`, or inline `text`) pre-wrapped.
- `links` uses inline `items` or an array source.
- `wide: true` spans the full grid width.
- `collapsible: true` makes the section header a click target with a `▸/▾`
  chevron that shows or hides the section body; `collapsed: true` sets the
  default state (e.g. a "Done epics" cards section at the bottom of a roadmap
  tab, hidden until clicked). The open/closed choice is remembered per browser
  in `localStorage` `boards.collapsedSections`, keyed by board + tab + section
  title. Works for every section type in both tabbed and flat boards.

Any source failure shows `ok:false` with its error inside that card instead of
breaking the board.

## Example board

`boards/sites.json`:

```json
{
  "id": "sites",
  "title": "Sites",
  "description": "uptime of the public front doors",
  "icon": "globe",
  "refreshSeconds": 60,
  "sources": {
    "sites": {"type": "probe", "items": [
      {"name": "Portavia", "url": "https://portavia.app"},
      {"name": "My Portavia", "url": "https://my.portavia.app"},
      {"name": "Hermes", "url": "https://hermes.gaialab.space"},
      {"name": "Gitea", "url": "https://gitea.gaialab.space"}
    ]}
  },
  "stats": [
    {"label": "Up", "source": "sites", "path": "0.ok", "hintSource": "sites", "hintPath": "0.status"}
  ],
  "sections": [
    {"title": "Front doors", "type": "probes", "source": "sites", "wide": true},
    {"title": "Links", "type": "links", "items": [
      {"label": "Portavia site", "url": "https://portavia.app"},
      {"label": "Gitea", "url": "https://gitea.gaialab.space"}
    ]}
  ]
}
```

## Examples in this repo

`examples/sites.json` (probes + links) and `examples/portavia-weekly.json`
(markdown from a file glob). Copy one to `~/.hermes/boards/` or fetch it:

```bash
curl -fsSL -A "Mozilla/5.0 Hermes" \
  https://raw.githubusercontent.com/fmsouza/hermes-boards/main/examples/sites.json \
  -o ~/.hermes/boards/sites.json
```


## Detail views (click a row to read it)

A `list` row can open a modal instead of an external URL — the page fetches a
second source with a placeholder filled from the row:

```json
"item": {"title": "title", "subtitle": "subtitle", "badge": "badge",
          "detail": {"source": "message", "param": "uid", "valuePath": "uid"}}
```

- `detail.source` — name of another source in the same board; its config strings
  use `{uid}` style placeholders (`param` names the query parameter; `valuePath`
  is the dot path in the row, defaulting to `param`). Never name the param
  `board`, `name`, `force` or `agent` — `/source` reserves those for itself
  (the source name is `name`), so the value is dropped before the provider runs;
  use e.g. `key`. The board editor warns about this.
- Mark such sources `"onDemand": true` so `/run` skips resolving them (they are
  only fetched when the modal opens, via `GET /api/plugins/boards/source?board=<id>&name=<source>&<param>=<value>`).
- The modal renders the resolved source: `data.text` pre-wrapped (plus `links`
  and `attachments` when present), or pretty JSON otherwise.

`command` sources accept `"json": true` — stdout is parsed as JSON into `data`
(a non-zero exit or unparsable output becomes `ok:false` with the error), which
is the usual way to build a board over a script (`python3 scripts/probe.py …`).

## Examples in this repo

- `examples/sites.json` — probes + links.
- `examples/portavia-weekly.json` — markdown from a file glob.
- `examples/boards/portavia-ops.json` + `examples/providers/portavia_ops.py` —
  tabbed business-ops board (Needs you / Support / Product / Weekly): health
  signals with tab jumps, a `feed` of what needs a person with next-step
  actions, support inbox lists with a **read-in-modal** detail source, stalest
  open Gitea issues, and the weekly report bullets as clickable cards.
- `examples/boards/cron-jobs.json` + `examples/providers/cron_jobs.py` — Hermes
  scheduled jobs and their run outputs (see "Cron job results board" below).
- `examples/boards/fleets-roadmap.json` + `examples/providers/fleets_board.py` —
  tabbed project-health board over a Gitea repo: Health signals + charts,
  Needs you, In flight, and a Roadmap tab with burn-up chart and progress
  `cards` (pace, ETA forecast, 14-day completion sparkline), every row and card
  opening a markdown detail modal with labelled links. The recipe for tabbed
  boards, `cards`, `subtitlePath`, tab-jump rows and clickable detail modals.
- `examples/boards/lightcraft-roadmap.json` + `examples/providers/lightcraft_board.py` —
  single Roadmap tab for `fred/lightcraft-mobile`: burn-up chart, open tickets
  by epic, initiative (`redesign`) and milestone-epic progress cards, each with
  a markdown detail modal.

Install a provider script where the board's command expects it, e.g.:

```bash
mkdir -p ~/.hermes/boards/scripts
cp examples/providers/*.py ~/.hermes/boards/scripts/
cp examples/boards/*.json ~/.hermes/boards/
```

## Creating a board with Hermes

Ask the agent: *"create a board for the homelab with a probe on each app and a table of VMs"*.
It writes `~/.hermes/boards/<id>.json`; the `Boards` page and the board's own rail
row appear (reload desktop plugins for the row).

## Cron job results board

Show Hermes scheduled jobs and their results as a board instead of hunting for
messages (`examples/boards/cron-jobs.json` + `examples/providers/cron_jobs.py`):

- Provider `cron_jobs.py` reads a profile's cron store (`<home>/cron` or
  `~/.hermes/profiles/<profile>/cron`): `jobs.json` plus the per-run
  `output/<job>/<YYYY-MM-DD_HH-MM-SS>.md` files, extracting the text after the
  last `## Response` header (or the monitor status header for script-only jobs).
  - `cron_jobs.py overview --profile <profile|default>` → stats (Jobs / Healthy /
    Attention / Next run), `jobs_rows` (schedule, delivery, last status, next
    run), `needs_rows` (failing/paused/stuck) and `runs_rows` (latest 20 runs).
  - `cron_jobs.py response --profile <p> --job <id> [--run <stamp>]` → `data.text`
    + `markdown: true` for the read modal; an unresolved `{run}` placeholder
    means "latest run".
- Board layout: `Needs attention` (empty = all healthy), `Scheduled jobs` (click a
  job → latest result in the modal), `Recent runs` (click a run → that run's
  result).
- **Multi-param detail rows:** `detail.params` maps query-param names to row
  fields, e.g. `{"source": "result", "params": {"job": "job", "run": "run"}}`,
  rendered as `&job=<row.job>&run=<row.run>` on `/source` (the single
  `param`/`valuePath` form still works).
- Scope it to the profile that owns the jobs with `"agents": ["<profile>"]` (or
  put the file in that profile's `boards/` dir). `refreshSeconds` controls how
  often the overview is re-read.

## Tabbed boards & feed sections

A board can become a tabbed page with a feed of clickable items that carry
next-step actions (built by the Pera Ops agent; merged from its local variant):

```json
{
  "id": "pera-ops", "agentProfile": "pera-ops",
  "tabs": [
    {"id": "today", "label": "Today", "source": "ops", "countPath": "attentionCount"},
    {"id": "all", "label": "All", "source": "ops"}
  ],
  "stats": [{"label": "Today", "source": "ops", "path": "attentionCount", "tab": "today"}],
  "sections": [
    {"tab": "today", "title": "Do now", "type": "feed", "source": "ops", "path": "attention"}
  ]
}
```

- `tabs`: `{id, label, source?, countPath?}` — a tab bar is drawn, each tab shows
  a count chip (from `countPath` on the tab's source data; a tab with id `today`
  also counts the `attention` array minus dismissed items; a tab without
  `countPath` shows no chip) and sections are
  filtered by `section.tab`. Stats with `"tab"` are clickable and jump to it.
- `feed` sections render one card per row: `key`, `title`, `detail`, optional
  `tag` + `tone` (`danger|warn|good|muted`), right-side `metric`/`unit`,
  `dismissable` (stored in `localStorage` under `boards.done`, with a
  “Show N done” toggle), click opens an item dialog with `facts` (`[[label,
  value]]`), `body` (markdown), `links` (`{label, url}`), and `actions`
  (`{label, prompt}`): pressing an action opens a new chat with that prompt
  pre-filled in the composer (`board.agentProfile` picks the profile; falls back
  to copying the prompt to the clipboard). Nothing is sent until Enter.
- Tabbed boards also support `list` rows with `item.detail` — they open the same detail modal as non-tabbed boards (`detail.render: "markdown"` renders the body as markdown). `item.tab` names a row field whose value is a tab id: a row without a `url`/`detail` then jumps to that tab (signal rows on an overview tab pointing at the tab they summarise). `detail` links may be plain URL strings or `{label, url}` objects; both render as labelled links in the modal.
- Tabbed boards use a page-like layout at full width (tabs bar → stats grid →
  responsive 2+ column sections); section headers reserve the subtitle line so
  titles align across columns whether or not a subtitle is set, and tabbed-page
  sections are **not** internally scroll-capped — they run their full length and
  the page scrolls (set `maxHeight` on a section to opt back into a scroller).
  Card-grid (non-tabbed) boards keep the capped scrollers for equal-height
  cards.

## Multi-source sidebar

The sidebar lists boards from every configured VM / host / agent, not just the
focused one. The plugin reads the app's agent roster (`host.agents()`), fetches
each agent's `/boards?agent=<profile>` through the Desktop API bridge
(`connectionId` + `profile`), assigns each board to its owning agent group
(scoped boards to the agents listed in `agents`; unscoped boards to the
`default` agent of that connection), and registers:

- a group header row per connection with a collapse toggle at the row end
  (`Hermes VM  ▾` / `Hermes VM  ▸`, `server` icon) — clicking the row toggles
  that VM's rows (state persisted in `localStorage` `boards.collapsedGroups`;
  the header contributes a tiny `/boards/group/<slug>` route that flips the
  state and returns to the Boards index). Collapse is applied **instantly**
  from the last fetched board list (no re-fetch) and hides rows through a
  `sidebarNav.prefs` `hide` contribution — rows keep their registration
  order/position, so expanding never appends a sublist at the end of the rail,
- an agent sub-header row when a connection has boards for more than one agent
  (`default` / `portavia`, `account` icon),
- one board row per board (plain title, board icon), whose route
  `/boards/v/<connectionId>/<profile>/<boardId>` loads the board (and its edit /
  delete / detail actions) from that agent's backend — regardless of which agent
  is focused. Unscoped single-source setups keep the plain `/boards/<id>` route.
- The Boards index page mirrors the same grouped layout with per-connection
  headings and agent sub-headings.

Roster rows without a Desktop bridge (e.g. browser Webapp) fall back to the
focused agent's boards, so single-source installs behave as before. When the
bridge IS present, a target that errors (e.g. “This device” has no Boards
backend installed) fails that row **instead of** falling back to `ctx.rest` —
otherwise a device with no plugin would mirror the focused remote's boards and
duplicate every row.

### Indenting the sidebar icons (plugin-only)

The sidebar nav API is flat (`label`, `codicon`, `path`, `tier`), but the icon
is rendered through `<Codicon name={codicon} />` whose class list is
`codicon-${name} <className>` — so passing a codicon string with trailing app
utility classes renders the icon with that margin/padding. The plugin indents
icons by depth (no tree characters in labels), implemented with injected CSS
(`<style id="hermes-boards-nav-style">`) because the app's portal shell renders
plugin rail rows as `button.portal-nav-row > span.portal-nav-row-icon +
span.portal-nav-row-label` (padding 8px + 16px icon + 10px gap at full width).
Each nesting level indents the row's **icon wrapper** by `calc((var(--nav-glyph-size)
+ (1rem - .375rem * var(--nav-p))) * level)` — 26px at full width, tracking the
rail's collapse animation — so the child icon starts at the parent title's x and
the row keeps its own icon→title gap. Rows are matched by `aria-label` inside
`[data-slot="rail-plugins"]` (classic shell: `button[data-tour="sidebar-nav-boards:…"]`).
No Desktop app patch is required.
## Styling & typography options

Boards are rendered with a typographic scale (page title, uppercase section labels,
tabular numerals in stats, body text, captions) and a fixed layout wireframe:
24px page padding, one 16px grid gap, uniform 12px-radius cards that stretch to
equal heights per row (CSS grid `align-items: stretch` + `height: 100%`), a
consistent card header row (icon + uppercase label + optional subtitle, right
badge), and every card body capped to a scroller (`maxHeight` per section, or
340px lists/tables, 320px markdown/links) so long content never blows up a card.
Stats sit in an auto-fit grid of equal cards with 2-line hint clamping; charts
centre vertically in their card; the Boards index uses equal-height cards with
actions pinned to the bottom. Options you can set in the JSON:

- `markdown` sections render real markdown: `#`–`####` headings, `**bold**`,
  `*italic*`, `` `code` ``, bullet and numbered lists, fenced code blocks,
  `---` rules, `[label](url)` and bare URLs (clickable). No raw text wall.
- Section header: optional `"icon": "<codicon>"`, `"subtitle": "…"` or
  `"subtitlePath": "<dot path into the section source data>"` (dynamic subtitle,
  e.g. a forecast line) next to the title; `"wide": true` spans the grid; tables are
  always wide.
- Stats: `"tone": "default|accent|warn|danger|muted"` or `"tonePath"` to read the
  tone from source data (e.g. `"derived.stats.2.tone"`) — colors the big number
  and highlights what needs attention.
- Lists: `"badgeVariants": {"system": "muted", "audience": "default"}` maps row
  badge values to app Badge variants (default, muted, success, warn, destructive,
  outline); rows show a hairline separator, hover tint, title/subtitle hierarchy,
  right-side badge + chevron/eye icon; `detail.render: "markdown"` renders the
  detail modal body as markdown (default `text` keeps pre-wrap text).
- `probes` render as rounded chips: status dot, name, `HTTP 200 · 24 ms` (or the
  error), wrapping across the card.
- `links` rows take an optional `description` and show the external-link glyph.
- `table` columns can set `"align": "right"` for numeric columns; the first
  column is emphasized.
- Board-level: `title`, `description`, `icon`, plus per-board colors from the
  app's theme variables (light/dark follow the app).

## Scoping boards to agents

A board can be limited to specific Hermes agents (profiles):

```json
{"id": "pera-ops", "title": "Pera Ops", "agents": ["pera"], ...}
```

- `"agents"` (or `"agent"`) takes a profile name or a list; omitted or `["*"]`
  means every agent. The frontend sends the active agent (the app's
  `host.state.profile`) as `?agent=<profile>` on `/boards`, `/run` and
  `/source`; the backend filters the list and refuses to run a board for
  another agent (`{ok:false, scoped:true}`).
- Dropping a board file in `~/.hermes/profiles/<profile>/boards/` scopes it to
  that profile implicitly (no `agents` field needed).
- The rail follows the active agent: switching agents re-syncs the per-board
  rows (the plugin subscribes to the profile atom), so scoped rows appear and
  disappear as you switch.
- `New board` in the Boards screen writes to the current home's `boards/` dir;
  for a profile-scoped board add `"agents": [...]` to the JSON (or create the
  file under the profile's `boards/` folder).
- `GET /boards?agent=<profile>` also lists each board's `agents` in the summary.

## Charts

Add a `chart` section over rows from a source (array of objects, or a
`{label: value}` map):

```json
{"title": "Open issues by label", "type": "chart", "icon": "graph",
 "source": "ops", "path": "derived.issue_labels",
 "chart": {"kind": "donut", "unit": ""}}
```

- `chart.kind`: `bar` (default), `line` (area+line) or `donut` (ring + legend
  with value and %).
- `chart.x` / `chart.y`: field names for the label and the number (default
  `label` / `value`).
- Optional: `chart.unit` (suffix on values, e.g. `%` or ` EUR`), `chart.height`
  (bar/line, default 200), `chart.colors` (donut palette; defaults to the app
  accent plus seven theme colors).
- Charts are inline SVG scaled to the card width, with hover titles showing the
  exact value and theme-aware gridlines/labels; empty/error states are styled
  notes.

## Editing boards in the app

The **Boards** screen has full CRUD:

- **New board** (top right) opens an editor with the id field and a starter JSON
  template. Saving writes `<hermes home>/boards/<id>.json`.
- **Edit** on a board card (or on the board page header) opens the same editor
  loaded with the current JSON; saving rewrites the file, clears its cache and
  refreshes the page.
- **Delete** (card or header) asks for confirmation and removes the JSON file;
  its rail row, page and ⌘K command disappear on the next sync.
- Saving runs simple checks and lists warnings (unknown source/section types,
  a section pointing at a source that does not exist, a table without columns)
  — warnings do not block saving.
- `id` in the JSON must match the board id you type; renaming a board = create a
  new one and delete the old.

## Backend routes

| route | purpose |
| --- | --- |
| `GET /api/plugins/boards/boards` | board summaries + boards folders |
| `GET /api/plugins/boards/run?board=<id>[&force=1]` | board definition + all sources resolved |
| `GET /api/plugins/boards/source?board=<id>&name=<source>&<param>=<value>` | resolve one (parameterised / onDemand) source |
| `GET /api/plugins/boards/board?id=<id>` | raw JSON text of one board file (editor) |
| `POST /api/plugins/boards/board` | create/update a board: `{id, text}`, validated, returns warnings |
| `DELETE /api/plugins/boards/board?id=<id>` | delete a board file |
| `POST /api/plugins/boards/refresh` | clear the source cache |
