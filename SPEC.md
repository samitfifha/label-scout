# Label Scout — Technical Specification (v1)

> Personal tool for **Gisco** (Tunisian DJ/producer, new alias of **Dixmount**).
> Goal: find, rank and track **record labels** (v1) and later **promoters/bookings** (v2)
> in **Europe and MENA** that fit his sound: **house, deep house, minimal / rominimal**.
>
> This document is written to be handed to Claude Code. Build milestone by milestone
> (section 13), run the tests after each one, and stop at each acceptance checkpoint.

---

## 1. Context

| Item | Value |
|---|---|
| Artist | Gisco (aka Dixmount), Tunis, Tunisia |
| Sound | House, deep house, minimal, rominimal (current EP also has breaks / tech house) |
| Current release | *Enter the Gisco* (NSM006), Nihil Sine Musica / Organic Society (Romania), 30 Sep 2025 |
| Seed URL | https://organicsociety.bandcamp.com/album/enter-the-gisco-nsm006 |
| Spotify | https://open.spotify.com/artist/6c5kjcm0jiskEsyaBCmtMt (new alias, very few listeners) |
| Target regions | Europe + MENA |
| Users | 2 people (Gisco + his collaborator). Runs locally. Not a product. |

**Key insight driving the design:** Gisco's scene lives on Bandcamp, Discogs, RA and SoundCloud,
not on Spotify/Beatport charts. Existing tools (Songstats, Viberate, Chartmetric) are
streaming-centric and say little about this scene. So v1 relies on:

1. **Bandcamp fan overlap** — people who supported Gisco's EP; the labels they also buy
   are labels whose audience already overlaps with his.
2. **Discogs scene data** — labels actively releasing in his styles, with country,
   release cadence and artist diversity.

## 2. Goals and non-goals

### Goals (v1)
- Collect label signals from Bandcamp and Discogs politely and reproducibly.
- Merge signals for the same label across platforms.
- Score and rank labels with a transparent, configurable formula.
- Export a **spreadsheet-ready CSV** (the team will share it as a spreadsheet later).
- Provide a local **dashboard** to filter and explore the ranking.

### Non-goals (v1)
- No multi-user web app, no auth, no hosting.
- No scraping of Resident Advisor, Beatport or Spotify (terms / API restrictions).
- No automatic emailing of labels.
- No ML. Plain, explainable scoring only.

## 3. Data sources and rules

| Source | Access | Use in v1 | Rules |
|---|---|---|---|
| **Bandcamp** | Public HTML pages + the public JSON endpoint used by fan pages | Supporters of seed releases, then each supporter's collection | ≥ 2 s between requests, disk cache, cap items per fan, identify with a clear User-Agent, skip private collections |
| **Discogs** | Official REST API, personal token (free) | Release search by genre/style/year → labels, countries, artists | Respect 60 req/min (authenticated), read token from env var `DISCOGS_TOKEN` |
| RA, SoundCloud, YouTube, Beatport | — | **Not in v1** (see section 15) | — |

**Important:** the Bandcamp HTML structure described below is based on its known layout but
**must be verified against a live page first**. Save real responses as test fixtures
(`tests/fixtures/`) and write parsers against those fixtures. If the structure differs,
adapt the parser, not the rest of the system.

### 3.1 Bandcamp details

**a) Supporters of a release** (`https://<account>.bandcamp.com/album/<slug>`)
- The "supported by" block contains links like `https://bandcamp.com/<username>?from=fanthanks`.
- Extract unique `<username>` values from `<a href>` containing `from=fanthanks`.
- The page shows only a subset of supporters. That is acceptable for v1.
  (Optional later: Bandcamp's internal "collectors" endpoint for the full list.)

**b) A fan's collection** (`https://bandcamp.com/<username>`)
- The page has `<div id="pagedata" data-blob="...">`, an HTML-escaped JSON object.
- Expected keys (verify):
  - `fan_data.fan_id` → numeric fan id
  - `item_cache.collection` → dict of items (first page)
  - `collection_data.last_token` → pagination token
  - `collection_data.item_count` → total items
- Next pages: `POST https://bandcamp.com/api/fancollection/1/collection_items`
  with JSON body `{"fan_id": <id>, "older_than_token": "<token>", "count": 100}`.
  Response: `{"items": [...], "more_available": bool, "last_token": "..."}`.
- Useful item fields (read with `.get()`, all optional): `item_url`, `band_name`,
  `item_title`, `item_type`, `purchased`.
- **The label/account is the subdomain of `item_url`** (e.g. `organicsociety`).
  Accounts can be labels *or* artists; keep both and mark `confirmed_label` only
  when a Discogs label matches (section 5).
- Stop at `max_items_per_fan` items per fan. Private or empty collection → log and skip.

### 3.2 Discogs details
- Endpoint: `GET https://api.discogs.com/database/search`
- Headers: `Authorization: Discogs token=<DISCOGS_TOKEN>`,
  `User-Agent: LabelScout/0.1 +<contact>`.
- Params per query: `type=release`, `genre=<genre>`, `style=<one style>`,
  `year=<one year>`, `per_page=100`, `page=<n>`.
- One query per (style × year), up to `max_pages_per_query` pages, stop when
  `pagination.pages` is reached.
- Useful result fields: `id`, `title` (format `"Artist - Title"`), `label` (list; take the
  first as primary label), `country`, `year`, `style`, `catno`.
- Ignore labels named `Not On Label`, `Self-released`, `White Label` (configurable list).
- Deduplicate releases by `id` (the same release appears under several styles).
- Handle `429` with exponential backoff (honour `Retry-After` if present).

## 4. Architecture

```
            config.yaml + .env
                    │
  ┌─────────────────┴─────────────────┐
  │           collectors              │
  │  bandcamp.py        discogs.py    │  ← HTTP via PoliteClient (rate limit, retry, cache)
  └─────────────────┬─────────────────┘
                    │ raw rows
               storage.py (SQLite)
                    │
         aggregate.py (per-label signals, merge by label key)
                    │
             scoring.py (0–100 score + breakdown)
                    │
        ┌───────────┴───────────┐
   export.py (CSV)        dashboard.py (Streamlit)
```

Principles: collectors only fetch and store raw data; all logic lives in aggregate/scoring
(pure functions, easy to test); re-scoring never re-downloads anything.

## 5. Project layout

```
label-scout/
├── pyproject.toml
├── README.md
├── config.yaml
├── .env.example                # DISCOGS_TOKEN=
├── .gitignore                  # .env, data/, caches
├── src/label_scout/
│   ├── __init__.py
│   ├── cli.py                  # argparse entry point
│   ├── config.py               # load + validate YAML into frozen dataclasses
│   ├── http_client.py          # PoliteClient: rate limit, retries, disk cache
│   ├── models.py               # dataclasses: BandcampItem, DiscogsRelease, LabelSignals, LabelScore
│   ├── normalize.py            # label_key(), bandcamp_account()
│   ├── storage.py              # SQLite schema + repository functions
│   ├── collectors/
│   │   ├── __init__.py
│   │   ├── bandcamp.py         # parse_supporters(), parse_fan_page(), collect()
│   │   └── discogs.py          # parse_search_page(), collect()
│   ├── aggregate.py            # raw rows → LabelSignals (merged)
│   ├── scoring.py              # LabelSignals → LabelScore
│   ├── export.py               # CSV writer
│   └── dashboard.py            # Streamlit app
└── tests/
    ├── fixtures/               # real saved HTML/JSON responses
    ├── test_normalize.py
    ├── test_config.py
    ├── test_bandcamp_parser.py
    ├── test_discogs_parser.py
    ├── test_aggregate.py
    ├── test_scoring.py
    └── test_export.py
```

Dependencies: `requests`, `beautifulsoup4`, `PyYAML`; optional `streamlit`, `pandas`
(extra `dashboard`); dev `pytest`, `ruff`. Python ≥ 3.10.

## 6. Configuration (`config.yaml`)

```yaml
artist:
  name: Gisco
  aliases: [Dixmount]
  released_on: [organicsociety, Nihil Sine Musica]   # flagged, not removed

bandcamp:
  seed_releases:
    - https://organicsociety.bandcamp.com/album/enter-the-gisco-nsm006
  extra_fans: []               # bandcamp usernames to add manually
  max_items_per_fan: 300
  min_seconds_between_requests: 2.0

discogs:
  genre: Electronic
  styles: [Minimal, Deep House, Tech House, House]
  years: [2024, 2025, 2026]
  max_pages_per_query: 5
  min_seconds_between_requests: 1.1
  ignored_labels: [Not On Label, Self-released, White Label]

regions:
  target: [europe, mena]
  europe: [Europe, UK, Germany, France, Romania, Italy, Spain, Netherlands, Belgium,
           Portugal, Switzerland, Austria, Poland, Czech Republic, Hungary, Bulgaria,
           Greece, Sweden, Denmark, Norway, Finland, Ireland, Serbia, Croatia, Slovenia,
           Ukraine, Lithuania, Latvia, Estonia, Slovakia, Moldova]
  mena: [Tunisia, Morocco, Algeria, Egypt, Lebanon, Jordan, Israel, Turkey, UAE,
         United Arab Emirates, Saudi Arabia, Qatar, Bahrain, Kuwait, Oman, Libya, Palestine]

scoring:
  weights:                     # normalised automatically
    fan_overlap: 0.40
    scene_activity: 0.25
    openness: 0.15
    recency: 0.10
    region: 0.10
  min_fan_overlap: 2           # keep label if fan_overlap >= this ...
  min_scene_releases: 3        # ... OR scene_releases >= this

paths:
  database: data/label_scout.sqlite
  cache_dir: data/cache
  export_csv: data/labels_ranked.csv
```

Validation rules (raise `ConfigError` with a clear message):
- `artist.name` required.
- Every region in `regions.target` must have a country list.
- Weights: only known keys, all ≥ 0, sum > 0; normalise to sum = 1.
- Paths resolve relative to the config file's folder.

## 7. Data model (SQLite)

```sql
CREATE TABLE IF NOT EXISTS bandcamp_fans (
    username      TEXT PRIMARY KEY,
    fan_id        INTEGER,
    source_url    TEXT NOT NULL,          -- seed release that led to this fan
    status        TEXT NOT NULL,          -- ok | private | error
    fetched_at    TEXT NOT NULL           -- ISO 8601 UTC
);

CREATE TABLE IF NOT EXISTS bandcamp_items (
    username      TEXT NOT NULL REFERENCES bandcamp_fans(username),
    item_url      TEXT NOT NULL,
    account       TEXT NOT NULL,          -- subdomain of item_url
    band_name     TEXT,
    item_title    TEXT,
    item_type     TEXT,
    PRIMARY KEY (username, item_url)
);

CREATE TABLE IF NOT EXISTS discogs_releases (
    release_id    INTEGER PRIMARY KEY,
    label         TEXT NOT NULL,          -- primary label name as on Discogs
    artist        TEXT,                   -- parsed from "Artist - Title"
    title         TEXT,
    year          INTEGER,
    country       TEXT,
    styles        TEXT,                   -- JSON array
    catno         TEXT,
    fetched_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_items_account ON bandcamp_items(account);
CREATE INDEX IF NOT EXISTS idx_releases_label ON discogs_releases(label);
```

All writes are upserts (`INSERT ... ON CONFLICT DO UPDATE`) so collectors are re-runnable.

Python dataclasses (`models.py`, frozen):

```python
@dataclass(frozen=True)
class LabelSignals:
    key: str  # normalised label key
    display_name: str  # best human name (Discogs name, else Bandcamp band_name/account)
    bandcamp_account: str | None
    discogs_name: str | None
    fan_overlap: int  # distinct fans owning >= 1 item from this account
    bandcamp_items: int
    scene_releases: int  # Discogs releases in target styles/years
    distinct_artists: int
    last_year: int | None
    country: str | None  # most frequent Discogs release country
    region: str  # europe | mena | other | unknown
    already_released: bool  # in artist.released_on
    sources: tuple[str, ...]  # ("bandcamp", "discogs")


@dataclass(frozen=True)
class LabelScore:
    signals: LabelSignals
    score: float  # 0–100, 1 decimal
    breakdown: dict[str, float]  # each component 0–1 before weighting
```

## 8. Label matching (`normalize.py`)

`label_key(name)`:
1. Remove Discogs duplicate suffix `" (2)"`.
2. Unicode NFKD → ASCII, lowercase.
3. Remove every non-alphanumeric character.
4. Repeatedly strip generic suffixes from the end: `recordings, records, rec, music,
   label, digital` — only if ≥ 3 characters remain.

Examples that must pass (doctests + unit tests):

| Input | Key |
|---|---|
| `Organic Society (2)` | `organicsociety` |
| `organicsociety` (Bandcamp subdomain) | `organicsociety` |
| `Cocoon Recordings` | `cocoon` |
| `Mëlodie Records` | `melodie` |

`bandcamp_account(url)`: subdomain of `*.bandcamp.com`, `None` otherwise (and for `www`).

A Bandcamp account and a Discogs label merge when their keys are equal. Add an optional
`aliases:` map in config (`{bandcamp_account: discogs_name}`) for manual fixes.

## 9. Scoring (`scoring.py`)

All components are in **[0, 1]**. Final score = `100 × Σ weightᵢ × componentᵢ`, rounded to 1 decimal.

| Component | Formula | Meaning |
|---|---|---|
| `fan_overlap` | `log1p(fans) / log1p(max_fans)` | Gisco's supporters also buy this label |
| `scene_activity` | `log1p(scene_releases) / log1p(max_scene_releases)` | Active in his styles |
| `openness` | `distinct_artists / releases` (Discogs; fallback Bandcamp distinct `band_name` / items); `0.5` if fewer than 3 releases | Releases many different artists → open to newcomers |
| `recency` | `1.0` if `last_year >= current_year - 1`, `0.5` if `== current_year - 2`, `0.2` older, `0.5` if unknown | Still releasing |
| `region` | `1.0` if region in target, `0.5` if unknown, `0.0` otherwise | Europe/MENA fit |

Rules:
- `max_*` are computed over the filtered label set; if max is 0 the component is 0.
- Filter before scoring: keep a label if `fan_overlap >= min_fan_overlap` **or**
  `scene_releases >= min_scene_releases`.
- Exclude various-artists placeholders (`Various` / `Various Artists`) from `distinct_artists`.
- `current_year` must be injectable (function argument) so tests are deterministic.
- Sort by score desc, then fan_overlap desc, then name.
- The breakdown is kept so the dashboard can explain every score.

## 10. CLI (`cli.py`)

```
label-scout --config config.yaml collect bandcamp     # supporters → fans → collections
label-scout --config config.yaml collect discogs      # style × year searches
label-scout --config config.yaml score                # aggregate + score + export CSV
label-scout --config config.yaml run                  # all of the above
label-scout --config config.yaml stats                # counts per table, top 10
```

Common flags: `--verbose` (DEBUG logging), `--no-cache`, `--limit-fans N` (dev/testing).
- Use `logging`, never `print` (except the final summary).
- Exit code `0` on success, `1` on config error, `2` on network failure with no data.
- Missing `DISCOGS_TOKEN` → clear message, skip Discogs, continue with Bandcamp.
- Show progress (e.g. `fan 4/21: pascalphilippe (126 items)`).

## 11. Outputs

### 11.1 CSV (`data/labels_ranked.csv`, UTF-8, comma-separated)

Spreadsheet-ready. Automatic columns first, then empty columns the team fills in:

| Column | Source |
|---|---|
| `rank` | computed |
| `label` | display name |
| `score` | 0–100 |
| `fan_overlap`, `scene_releases`, `distinct_artists`, `last_year` | signals |
| `country`, `region` | Discogs |
| `bandcamp_url` | `https://<account>.bandcamp.com` |
| `discogs_url` | `https://www.discogs.com/search/?q=<name>&type=label` |
| `sources` | `bandcamp+discogs` |
| `already_released` | yes / no |
| `score_fan`, `score_scene`, `score_openness`, `score_recency`, `score_region` | breakdown |
| `demo_contact` | *empty — filled manually* |
| `demo_policy` | *empty (email / LabelRadar / Trackstack / closed)* |
| `status` | *empty (to contact / sent / replied / signed / rejected)* |
| `sent_date`, `follow_up_date`, `notes` | *empty* |

Re-exporting must **not** erase manual columns: if the CSV exists, merge manual columns
back by `label` key before writing (document this behaviour in the README).

### 11.2 Dashboard (`dashboard.py`, Streamlit)

Run: `streamlit run src/label_scout/dashboard.py -- --config config.yaml`

- Sidebar filters: region (multi), min score, source (bandcamp / discogs / both),
  hide `already_released`, text search.
- Main: KPI row (labels found, in target regions, both sources), sortable ranked table
  with links, horizontal bar chart of the top 20 scores.
- Detail panel when a label is selected: score breakdown (5 components), Bandcamp
  items owned by Gisco's fans, Discogs releases in the window.
- Reads only from SQLite/CSV; never triggers network calls.

## 12. Engineering standards (clean code)

- Type hints everywhere; `from __future__ import annotations`.
- Frozen dataclasses for config and domain objects; no global mutable state.
- Pure functions for parsing, aggregation and scoring; I/O isolated in collectors,
  storage, export.
- `PoliteClient` (`http_client.py`): one `requests.Session`, configurable min interval per
  host, retries with exponential backoff on 429/5xx (max 4), timeout 20 s, disk cache
  keyed by `sha256(method + url + body)` with a TTL (default 7 days), custom User-Agent.
- No secrets in code or config: token only from env (`python-dotenv` optional).
- Parsers tolerate missing fields (`.get()`), log and skip bad items, never crash a whole run.
- `ruff check` and `ruff format` clean; line length 100.
- Small functions with docstrings on public functions; no dead code, no commented-out code.
- Tests with `pytest`, **no network in tests** (fixtures + a fake client).

## 13. Milestones and acceptance criteria

| # | Milestone | Done when |
|---|---|---|
| M1 | Skeleton: pyproject, config loading/validation, normalize, models, SQLite schema | `pytest` green for config + normalize; `label-scout --help` works |
| M2 | `PoliteClient` + Bandcamp collector | Fixtures saved from real pages; parser tests green; a live run on the seed collects ≥ 15 fans and their items into SQLite |
| M3 | Discogs collector | Parser tests green; live run fills `discogs_releases` for all style × year queries, deduplicated |
| M4 | Aggregation + scoring | Unit tests cover merge by key, filters, each component, weight normalisation, deterministic `current_year` |
| M5 | CSV export with manual-column preservation | Test proves manual columns survive a re-export |
| M6 | Dashboard | Opens locally, filters work, detail panel shows breakdown |
| M7 | README | Setup (venv, install, token), commands, how scoring works, how to tune `config.yaml`, data/legal notes |

**Final acceptance:** on a clean machine, `pip install -e ".[dashboard,dev]"`, set the token,
`label-scout run`, then the dashboard shows a ranked list where Organic Society appears
flagged as `already_released`, and the top 20 are mostly minimal / deep house labels from
Europe or MENA.

## 14. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Bandcamp HTML/JSON changes | Parsers isolated + fixture tests; fail soft, log clearly |
| Few supporters on the seed EP (≈ 21) | Add more seeds: other Dixmount/Gisco releases, releases of reference artists, `extra_fans` |
| Bandcamp accounts that are artists, not labels | `confirmed_label` when matched on Discogs; filter in dashboard |
| Name mismatches across platforms | `label_key` + manual `aliases` map |
| Big generic labels dominate | Openness + region components; optional `max_scene_releases` cap later |
| Rate limiting / blocking | Low request rate, cache, caps per fan, one run per week is enough |

## 15. Roadmap after v1

**v2 — Bookings (promoters & clubs)**
- Input: reference artists close to Gisco (from v1 top labels' rosters + manual list).
- Data: event lineups for those artists in Europe/MENA. RA has no public API and
  restricts scraping → use **manual import** (CSV of events copied by hand) or
  Bandsintown/Songkick APIs where terms allow.
- Output: promoters/clubs ranked by how often they book artists at Gisco's level, per city.

**v3 — Pipeline**
- Sync the CSV/spreadsheet `status` columns to a Trello board (one card per label/promoter,
  lists = status) or to the shared spreadsheet.
- Follow-up reminders.

**v4 — More signals**
- Discogs label endpoint for full history and vinyl presence.
- YouTube Data API (official) for label channels.
- SoundCloud only if API access is granted.
- Reference-artist seeds: run the Bandcamp fan-overlap on similar artists' releases too.

## 16. Prompt to start Claude Code

```
Read SPEC.md. Build Label Scout milestone by milestone (section 13), starting with M1.
Follow the engineering standards in section 12. After each milestone, run pytest and
ruff, show me the results, and wait for my go before the next one. For M2, first fetch
and save the real seed release page and one fan page as fixtures, and confirm the
Bandcamp structure in section 3.1 before writing the parser.
```
