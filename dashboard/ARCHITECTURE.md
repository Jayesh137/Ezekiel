# Ezekiel: phone app architecture

> A read-only, installable phone app with one job: **show the wallets that
> matter, and why.** First his Hyperliquid accounts (the ones to follow), then
> the candidates that may be his, most likely first. Every address opens its
> Hypurrscan wallet page.
> Scope: the `/review` route of this dashboard, its UI kit, and the PWA shell
> that installs it. The rest of the dashboard is described in
> [`../docs/architecture.md`](../docs/architecture.md).

---

## 1. Purpose

The owner copy-trades the target by hand, from a phone. What the phone needs
is short: which accounts are his, which wallets might be, and why each one is
on the list.

1. **Every address is one tap from its Hypurrscan wallet page**
   (`https://hypurrscan.io/address/<full address>`).
2. **It installs on the home screen** and opens full-screen like an app.
3. **It never presents stale or missing data as a current answer.**

**Kept simple on purpose (the owner's call, 2026-12-11):** the app is a list of
wallets and why. Detection machinery (hedge match, Base, relays, the close
watch, tripwires, X accounts) stays in the backend and on the desktop
dashboard; it reaches the phone only as a candidate and its reason. A new
vector never gets its own card here.

What it is deliberately **not**:

- **Not a writer.** Nothing on the phone feeds the pipeline, so it holds no
  GitHub token and has no auth surface. A ruling stays
  `python scripts/casebook.py rule`.
- **Not a live Hyperliquid client.** Hypurrscan already shows live state one
  tap away.
- **Not an alert channel.** ntfy already does that.

---

## 2. Stack

**Svelte on Vite, via SvelteKit**, the stack the dashboard already runs. The
app is a route inside it, not a second project.

| Piece | Version | Role |
|---|---|---|
| Svelte | 5 | Components. Existing pages use legacy syntax (`export let`, `$:`), and the new code matches them. |
| Vite | 6 | Dev server and bundler (`npm run dev` / `npm run build`) |
| SvelteKit | 2 | Routing, `$app/paths` base handling, built-in service-worker bundling |
| `@sveltejs/adapter-static` | 3 | Emits a static site with the `index.html` fallback |
| `svelte/transition`, `svelte/easing` | built in | All motion. No animation library. |
| GitHub Pages | — | Hosting, via `.github/workflows/deploy-dashboard.yml` on push to `dashboard/**` |
| `node --test` | built in | Unit tests (`npm test`), network-free |

**No new dependencies**, including no Tailwind; see §13 for why.

---

## 3. System context

```
 GitHub Actions (Python detectors)
   trace.yml ──► data/connected/latest.json     (his accounts, with evidence)
   trace.yml ──► data/casebook/latest.json      (every suspect, ranked)
        │  committed to main
        ▼
 raw.githubusercontent.com/Jayesh137/Ezekiel/main/data/...   ◄── fetch() at open
        ▲
        │
 iPhone home-screen icon ──► jayesh137.github.io/Ezekiel/review   (GitHub Pages)
        │                         │
        │                         └─ service worker: caches the APP SHELL only
        ▼
 tap an address ──► hypurrscan.io/address/0x…   (opens outside the app)
```

### Backend: none, deliberately

The "backend" already exists and already runs for free:

- **Compute**: the Python detectors on GitHub Actions.
- **Storage and API**: the committed JSON, served by `raw.githubusercontent.com`
  with CORS open.
- **Hosting**: GitHub Pages.

A server would add an account, an uptime burden and a second copy of the data,
all to return the same JSON. Each item below turns a server from overhead into
a requirement:

| If you later want… | You need | Right choice here |
|---|---|---|
| Buttons that write back ("him", "not him") | Something holding a GitHub token off the phone | A Cloudflare Worker (free tier) that calls `workflow_dispatch`, or the existing Google Apps Script relay |
| Native push notifications to the PWA | A push server with VAPID keys | The same Worker. ntfy covers this, so probably never. |
| A **private** list | Auth in front of the data | Move the data out of the public repo. That is a whole-project change (§11). |

The data is **not** baked into the build. It is fetched when the app opens, so
it is always as fresh as the last committed run.

---

## 4. Files

```
dashboard/
├── ARCHITECTURE.md
├── scripts/make_icons.mjs             draws the PNG icons (node:zlib, no deps)
├── scripts/check_pwa_build.mjs        asserts the build is installable (npm run check:pwa)
├── static/
│   ├── manifest.webmanifest
│   ├── icon-180.png                   apple-touch-icon
│   ├── icon-192.png
│   └── icon-512.png
└── src/
    ├── app.html                       manifest + apple-* meta, viewport-fit=cover
    ├── app.css                        motion, radius and elevation tokens; reduced motion
    ├── service-worker.js              app-shell cache
    ├── lib/
    │   ├── api.js                     fetchCasebook, fetchConnected, addressUrl, shortAddr
    │   ├── casebook.js                rankedFeed, isNew, seen marker, chips, reason line
    │   ├── connected.js               hisAccounts, explorer links, evidence lines
    │   ├── review.js                  avatar, freshness, vector labels
    │   └── ui/                        the UI kit (§13), usable by any page
    │       ├── Avatar.svelte               identicon from the address
    │       ├── Segmented.svelte            segmented control (Connected page)
    │       ├── Skeleton.svelte             loading placeholder
    │       ├── Toast.svelte + toast.js     toast host + store
    │       └── toast.test.js
    └── routes/
        ├── +layout.svelte             no sidebar / bottom nav on /review
        └── review/
            ├── +page.svelte           the page: two lists
            ├── LinkedPost.svelte      one of his accounts
            └── CasePost.svelte        one candidate
```

**The boundary that matters:** the libraries hold every decision (which
wallets, in what order, what counts as new) as pure functions over plain
objects, each covered by its `*.test.js`. Components only render and handle
taps.

---

## 5. Experience

### 5.1 Screen

```
┌──────────────────────────────────────┐
│ Ezekiel  Updated 7m ago          ⟳   │  sticky, blurred header
├──────────────────────────────────────┤
│ His accounts (3)                      │
│ ┌──────────────────────────────────┐ │
│ │ (av) Target (main account)   HIS │ │  LinkedPost
│ │      0x45d2…4029                 │ │
│ │ The account the owner copies…    │ │  why it is his
│ │ $69.90M on Hyperliquid · 52 pos. │ │
│ │ ▸ Evidence and links             │ │
│ │ [Hypurrscan]              [Copy] │ │
│ └──────────────────────────────────┘ │
├──────────────────────────────────────┤
│ Candidates (10)                       │
│ ┌──────────────────────────────────┐ │
│ │ (av) 0xda09…4f52  #1   ●   2.0%  │ │  CasePost
│ │                       0.20%–9.1% │ │
│ │ Paid his private deposit addr…   │ │  why it is a candidate
│ │ ↑ Shared private infra ↓ Capital │ │
│ │ $6 on Hyperliquid       [Copy]   │ │
│ └──────────────────────────────────┘ │
│ N less likely ones are on Casebook   │
└──────────────────────────────────────┘
```

Clean means: generous spacing; one accent; mono only for addresses; `tabular-nums`
on figures; status colours carry meaning only. A candidate's figure is the
casebook's central likelihood with its band beside it, never dressed up: making
a wallet feel more likely by how it looks is the same failure as fitting a tier
to the story.

### 5.2 Interactions

| Action | Result |
|---|---|
| Tap an address or **Hypurrscan** | Opens Hypurrscan in Safari's in-app browser |
| **Copy** | Copies the full address. Toast "Address copied". |
| **Evidence and links** | Expands his account's evidence, money flows, sources and every other chain's explorer |
| **⟳** | Refetches both files. A failed refresh keeps what is on screen. |

### 5.3 Motion

- Pressed buttons `scale(0.94-0.97)` at 100ms: feedback, not decoration.
- Toast 180ms, `ease-out`. Nothing else moves.
- `prefers-reduced-motion: reduce` sets every duration to 0.

---

## 6. Logic

```
hisAccounts(connected)   (src/lib/connected.js)
    the rows of data/connected/latest.json's `his_hl` group, in the builder's
    order (target first): config's wallets that Hyperliquid knows

rankedFeed(casebook, 10)   (src/lib/casebook.js)
    data/casebook/latest.json cases
      minus known, excluded, ruling == not_him, rank == null, hl.on_hl != true
    index order (the casebook's own ranking by central likelihood), first 10
```

**His accounts come from config, never from a tier** (ground truth is config
only). A wallet ruled his with `casebook.py rule … him` joins
`known_self_wallets`, and appears here once it exists on Hyperliquid; his
wallets on other chains are on the dashboard's Connected page.

**Candidates are the casebook**, because a lead the roster has forgotten still
appears there with its history (docs/superpowers/specs/2026-10-08-casebook-design.md).
A candidate is numbered by its place in this list; the casebook's own rank also
counts his known wallets. The count beyond ten links to the Casebook page.

**Dots** mark candidates whose `last_change` is newer than the previous visit
(`localStorage` key `ezekiel.casebook.seen.v1`, read once and written on the
first successful load, so a dot does not vanish under your finger). If storage
is unavailable there are no dots; nothing else depends on it.

**Freshness**: `freshness(iso, nowMs)` → `{ minutes, level }`, `ok ≤160`,
`warn ≤360`, `stale`, or `unknown`, on the casebook's `computed_at` (the
thresholds `+layout.svelte` uses). Stale shows a red line above the lists.
Every formatter returns `'—'` for null; nothing coerces a missing value to 0.

**Avatars**: `avatar(address) → { a, b, angle }`, two hues and an angle from an
FNV-1a hash of the lowercased address. Deterministic and pure.

---

## 7. Installability (PWA)

### 7.1 Why a PWA

The App Store costs $99 a year plus review, which is pointless for a private
tool. **Safari → Share → Add to Home Screen** is free and immediate, and with
the tags below the app launches full-screen with its own icon and its own
place in the app switcher.

### 7.2 Manifest

```json
{
  "name": "Ezekiel Review",
  "short_name": "Ezekiel",
  "start_url": "/Ezekiel/review",
  "scope": "/Ezekiel/",
  "display": "standalone",
  "background_color": "#0a0a0f",
  "theme_color": "#0a0a0f",
  "icons": [
    { "src": "/Ezekiel/icon-192.png", "sizes": "192x192", "type": "image/png" },
    { "src": "/Ezekiel/icon-512.png", "sizes": "512x512", "type": "image/png" }
  ]
}
```

Paths carry the `/Ezekiel` base (`svelte.config.js` → `paths.base`).

### 7.3 `app.html`

```html
<link rel="manifest" href="%sveltekit.assets%/manifest.webmanifest" />
<link rel="apple-touch-icon" href="%sveltekit.assets%/icon-180.png" />
<meta name="apple-mobile-web-app-capable" content="yes" />
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
<meta name="apple-mobile-web-app-title" content="Ezekiel" />
<meta name="theme-color" content="#0a0a0f" />
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
```

iOS reads only `apple-touch-icon` for the home screen.

### 7.4 Icons

`scripts/make_icons.mjs` draws an opaque square tile (iOS rounds the corners
itself) with the story ring and an "E", using a minimal PNG encoder on
`node:zlib`. The ring sits inside the maskable safe zone. The PNGs are
committed, and the script is run by hand.

### 7.5 Service worker

- **App shell is cache-first**, keyed on `$service-worker`'s `version`, with
  old caches deleted on `activate`.
- **Data is never cached.** Requests to `raw.githubusercontent.com` go
  straight to the network. A cached list shown offline would present a
  stale answer as current. Offline, each list says it could not load.

### 7.6 Links out

`target="_blank" rel="noopener noreferrer"`. In a standalone iOS PWA this
opens Safari's in-app browser over the app, and **Done** returns to the same
scroll position.

Every address links to Hypurrscan. His accounts' other explorers sit inside
"Evidence and links" (`explorerLinks` in `src/lib/connected.js`; the
Connected page shows them all). Every link is built from the full address,
and a shortened address gets none. Both `connected.test.js` and
`tests/test_wallet_links.py` pin this.

---

## 8. Data contract

The app reads only these fields. Renaming or removing one breaks the phone.

**`data/casebook/latest.json`** (Candidates): `computed_at`, and for each of
`cases[]`: `.address`, `.rank`, `.known`, `.excluded`, `.ruling`, `.p`, `.p_now`,
`.p_ceiling`, `.families` (`{family: [now, central, ceiling, state]}`), `.why`
(falling back to `.headline`), `.cluster_size`, `.last_change`, and `.hl.on_hl`,
`.hl.value`, `.hl.month_volume`, `.hl.probed_at`.

**`data/connected/latest.json`** (His accounts, and the dashboard's Connected
page; written by `scripts/build_connected.py` in trace.yml): `computed_at`,
`groups[]` (`.id`, `.title`, `.blurb`; the phone lists group `his_hl`), and for
each of `wallets[]`: `.address`, `.label`, `.group`, `.status`, `.target`,
`.headline`, `.evidence[]`, `.sources[]` (`.label`, `.url`: only https is
rendered), `.chains[]`, `.flows[]` (`.direction`, `.counterparty`, `.asset`,
`.amount`, `.usd`, `.count`, `.first`, `.last`, `.via`), `.perimeter`, `.tier`,
`.vectors[]`, `.casebook` (`.rank`, `.p`, `.families[]`), `.sentinel`, and `.hl`
(`.on_hl`, `.role`, `.value`, `.value_source`, `.perp_value`, `.positions`,
`.month_volume`, `.last_fill_ms`). The Connected page also reads `counts`,
`inputs`, `hedge_note`, `book` and `hedges[]`.

---

## 9. Failure behaviour

| Situation | Shows |
|---|---|
| Casebook fetch fails | Candidates says "Couldn't load the candidates. That is not the same as none." His accounts is untouched. |
| Connected fetch fails | His accounts says "Couldn't load his accounts. That is not the same as none." Candidates is untouched. |
| A refresh fails | What is on screen stays |
| Data over 6h old | Red line above the lists; the lists still render, clearly dated |
| No candidate on Hyperliquid | "No candidate on Hyperliquid right now." |
| Figure absent | `—` |
| Malformed address | Plain text, no link |
| Storage unavailable | No dots |
| Offline | Shell loads from cache; both lists say they could not load |
| Alert delivery is down (`data/alerts/latest.json`) | The layout's ALERTING IS DOWN banner, kept on the phone shell. It is the one fault that means ntfy will not reach this device. |

---

## 10. Testing

- **`connected.test.js`**: `hisAccounts`, sections, explorer links from the
  full address only, evidence lines.
- **`casebook.test.js`**: `rankedFeed` exclusions and order, dots, formatting.
- **`review.test.js`**: vector labels, avatar determinism, freshness thresholds.
- **`toast.test.js`**: queue, dismiss.
- **Build check**: `npm run check:pwa` (also a CI step in `test.yml`): the
  manifest, icons and `service-worker.js` are in `build/`, `start_url` carries
  `/Ezekiel`, and the prerendered pages carry the iOS tags.
- **Rendered check** against live data (`npm run dev`, which reads main's
  JSON). Three traps:
  - **Chrome on Windows will not make a window narrower than ~500px.** Load the
    page in a 390px `<iframe>` on a probe page and measure there.
  - **Headless `--virtual-time-budget` does not advance CSS animations or
    resolve service-worker promises.** Drive Chrome over CDP for the SW.
  - **`vite preview` does not behave like Pages.** Serve `build/` with a small
    server mapping `/Ezekiel/x` to `x.html`.
- **Measured 2026-12-11** (the simplification): in a 390px iframe, 0 elements
  past the edge; 13 cards (3 accounts, 10 candidates); 18 of 18 Hypurrscan
  links carry the full address.
- **On the phone**: Add to Home Screen, confirm it launches standalone on
  `/review`, and confirm an address opens Hypurrscan.

---

## 11. Privacy

The Pages site and the repo are **public**. Anyone with the URL can read this
list, just as they can the dashboard and the raw JSON.

---

## 12. Later, if wanted

- **Write-back** ("him" / "not him") via a Worker and `workflow_dispatch`.
- **Web Push**, which needs a push server. ntfy covers this.

---

## 13. UI kit: where each piece comes from

The owner pointed at ten sources. Measured on 2026-09-22:

| Source | What it is | Tech | Usable here? |
|---|---|---|---|
| ui.shadcn.com | 70+ primitives | React + Tailwind (shadcn CLI) | Patterns only. Its Svelte port is shadcn-svelte, see below. |
| beui.dev | 124 motion components (Bottom Sheet, Dock, Swipeable List, Notification Stack, Number Animation…) | React 19, Tailwind 4, Framer Motion | Patterns only |
| rareui.com | 20+ novelty components (Fluid Orb, Folder, Duration Picker…) | React, Motion, shadcn CLI | Not needed |
| reui.io | 1,149 shadcn compositions (Data Grid, Timeline, Kanban…) | React, shadcn | Patterns only |
| coss.com/ui | 55 components on Base UI (incl. **Segmented Control**, **Meter**) | React | Patterns only |
| transitions.dev | 43 transitions (Success check, Skeleton reveal, Toast, Sheet, Notification badge…) | CSS / React | CSS ports |
| beautifului.dev | 21 AI-agent patterns (Chat Composer, Thinking, Approval Card…) | copy-paste | Not applicable: no chat here |
| ui-skills.com | Agent skills plus a playbook | — | **Adopted as rules**: 44px touch targets, `tabular-nums`, matched nested radius, scale-on-press, aspect ratios against layout shift |
| designsystemchecklist.com | A checklist (Foundations, Design language, 29 core components with required states) | — | **Adopted as the acceptance bar** for each kit component |
| emilkowal.ski/ui/you-dont-need-animations | Animation rules | — | **Adopted**: §5.4 |

**Decision: hand-port the patterns this app needs into
`src/lib/ui/`, in Svelte, with no dependencies.** (2026-12-11: the
simplified app dropped `Sheet`, `ProgressRing`, `Pips` and the success
check; nothing else used them.) The alternatives were:

- **Adopt shadcn-svelte plus Tailwind v4 plus bits-ui.** This is the only real
  Svelte route into the shadcn ecosystem, and it is rejected for this app.
  Tailwind's preflight resets base styles globally, so it would restyle all
  eight existing dashboard pages, which are built on plain CSS variables.
  It would also pull in three dependencies for eight small components. If the
  whole dashboard is ever redesigned, this becomes the right call, and the kit
  below keeps shadcn's component names so a swap is mechanical.
- **Wrap React components.** Rejected outright: it means two frameworks in one
  bundle on a phone.

| Kit component | Pattern taken from | Checklist states it must meet |
|---|---|---|
| `Avatar` | shadcn/coss Avatar, with a generated identicon in place of an image | sizes, shape, accessible label (the address) |
| `Segmented` | coss Segmented Control | selected state, keyboard (arrow keys), 44px targets, `role="tablist"` |
| `Skeleton` | shadcn Skeleton plus transitions.dev skeleton reveal | shapes, reduced motion |
| `Toast` | shadcn Sonner / transitions.dev toast | timeout (4s), stacking (max 3), reduced motion, `role="status"` |

Tokens are added to `app.css`, not a new file, so every page shares them:
`--radius-sm/md/lg`, `--dur-fast` (100ms), `--dur` (180ms), `--dur-slow`
(240ms), `--ease-out` and `--shadow-sheet`.

**2026-09-23: the whole dashboard now shares one design**
(`docs/superpowers/specs/2026-09-23-dashboard-restyle-design.md`). Still no
dependencies. The palette moved from neon-on-navy to quiet zinc neutrals with
one indigo interaction accent (`--accent`); status colours carry meaning only.
The legacy token NAMES are unchanged, so this app took the new values with no
edit. Additions: `--accent`, `--tint-*` soft fills, `--border-subtle/strong`,
`--shadow-card`, global `.btn`/inputs/`.kicker`/`.loading`, the inline-SVG
`ui/Icon.svelte`, and `ui/chartTheme.js` — the one Chart.js theme every chart
imports, mirroring the tokens because a canvas cannot read CSS variables.
Figures are Inter `tabular-nums` (`.num`); JetBrains Mono (`.mono`) is kept for
addresses, hashes and code names.
