# Label Scout

Personal tool for **Gisco** (Tunisian DJ/producer, alias of Dixmount) to find, rank and track
**record labels** in **Europe and MENA** that fit his sound: house, deep house, minimal /
rominimal. Two users, not a product. The full specification is in [`SPEC.md`](SPEC.md).

> **About this repository.** This is the public copy of the project. It ships without any
> collected data, and the Bandcamp usernames in the test fixtures are pseudonyms. The
> working instance, with its data and its weekly update workflow, runs from a private
> repository.

The scene lives on Bandcamp and Discogs rather than on streaming charts, so the ranking
combines:

1. **Bandcamp fan overlap**: the people who supported Gisco's release, and the labels they
   also buy;
2. **Discogs scene data**: labels releasing in his styles, with country, release cadence and
   artist diversity.

## How it works

```
config.yaml + .env
        |
collectors   bandcamp  ->  seed release supporters -> their collections
             discogs   ->  release search per (style, year)
             enrich    ->  name/location + Discogs catalogue of the fans' labels
        |   (polite HTTP client: rate limit per site, retries, 7-day disk cache)
SQLite (data/label_scout.sqlite)
        |
aggregate  ->  one entry per label, Bandcamp and Discogs merged by normalised name
scoring    ->  0-100 score with a 5-part breakdown
        |
CSV export (data/labels_ranked.csv)      Streamlit dashboard
```

Collectors only download and store. Scoring is pure and offline: re-scoring after a config
change never downloads anything.

## Setup

Python 3.10 or newer.

```bash
git clone https://github.com/samitfifha/label-scout.git && cd label-scout
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dashboard,dev]"
cp .env.example .env        # then put your Discogs token in it (optional, see below)
```

**Discogs token (optional).** The Discogs search also works anonymously, at 25 requests per
minute instead of 60. A token makes collection about twice as fast: create one on discogs.com
under *Settings > Developers > Generate new token*, and set `DISCOGS_TOKEN` in `.env` (next to
`config.yaml`) or in your environment. Never commit it.

## Commands

```bash
label-scout run                  # collect everything, enrich, score and export the CSV
label-scout collect bandcamp     # seed supporters -> fan collections
label-scout collect discogs      # one search per (style, year)
label-scout collect enrich       # profiles + Discogs catalogue of the fans' labels
label-scout collect tracked      # labels added in the dashboard (inputs.yaml)
label-scout score                # offline: aggregate, score, export the CSV, print the top 20
label-scout bookings             # offline: rank promoters and clubs from the events
label-scout digest [--output F]  # offline: weekly summary (follow-ups, what's new, top)
label-scout trello               # sync tracked labels/promoters to Trello (needs keys)
label-scout stats                # rows per table and the top 10
streamlit run streamlit_app.py   # dashboard on http://localhost:8501
```

Global options go **before** the command: `--config PATH` (default `config.yaml`),
`--verbose` (debug logs), `--no-cache` (refetch everything; the cache is then refreshed),
`--limit-fans N` (only the first N fans, for quick tests).

Exit codes: `0` success, `1` configuration error, `2` network failure with nothing collected.

A first full run without a token takes about 35 minutes (mostly enrichment: ~200 labels at a
polite pace). Later runs within 7 days are served from the cache in `data/cache/`.

## Using the dashboard

The tabs:

- **This week**: follow-ups due (labels, promoters and clubs whose follow-up date has passed
  or comes within a week, or marked *sent* for 14 days with no reply), labels that entered
  the top 20 and new releases on top labels since the previous update.
- **Ranking**: filters in the sidebar (search, region, score, source, tracking status, tracked
  labels only), the ranked table (click a row to select a label), the top-20 chart, and the
  selected label's details: its **Discogs contact and links** (the demo email is often
  there), score breakdown, the fans' Bandcamp items, its Discogs releases, a **Tracking**
  form (status, demo policy, demo contact - pre-filled from Discogs -, sent and follow-up
  dates, notes) and a **Pitch email**: a draft filled with the label's data and yours, with
  a button opening your email app. The template is shared by all labels and editable there
  (variables `${label}`, `${example_release}`, `${fans}`, `${artist}`, `${city}`,
  `${latest_release}`, `${links}`; a first line `Subject: ...` sets the subject). Saved
  tracking goes to `data/tracking.csv` and into the CSV export.
- **Add links**:
  - **Seed releases**: Bandcamp release links (`.../album/...` or `.../track/...`) whose
    supporters join the fan overlap, e.g. another Gisco/Dixmount release or a release of an
    artist with a similar sound. Seeds from `config.yaml` are listed too. A new seed's
    Bandcamp tags are checked against your styles (`discogs.styles` and
    `bandcamp.seed_keywords`): an off-style release is only saved after "Add anyway", since
    its supporters would pull the ranking towards another sound.
  - **Tracked labels**: any page of a label's Bandcamp, or its Discogs label page. Tracked
    labels are always ranked (marked ★) and enriched, even if no supporter owns them.

  Links are saved at once in `inputs.yaml` and used by the next update; each one shows
  whether it has been processed yet.
- **Update**: the date of the data, the latest update run, and an **Update now** button
  (hosted dashboard only; locally, run `label-scout run`).
- **Bookings** (promoters and clubs, see below).

## Bookings: promoters and clubs

No event platform offers open access (Resident Advisor has no public API; Bandsintown and
Songkick restrict their keys), so the events are entered by hand and the tool does the rest.
In the dashboard's **Bookings** tab:

1. **Reference artists**: artists at a level and sound close to Gisco's. The tool suggests
   the artists releasing on the top-ranked labels (`bookings.suggestion_labels`); add or
   dismiss them, or type your own. Each one links to its Resident Advisor and Bandcamp
   search, to find its past gigs; the Events tab has a short guide for entering them fast.
2. **Events**: add the gigs you see (RA, Instagram...) with the form, or import a CSV file
   (from a spreadsheet: *File > Download > CSV*; a template is downloadable). Columns: date
   (2026-05-30 or 30/05/2026), city, country, venue (or club), promoter (or organiser),
   lineup (or artists; one per line, or separated by `;`), link, note. Bad rows are listed and
   skipped; an event already saved (same link, or same date and place) is not duplicated.
3. **Promoters & clubs**: ranked separately, per city if you like. A promoter is identified by
   its name, a club by its name and city. Each gets a 0-100 score:

   | Component | Meaning |
   |---|---|
   | `affinity` | distinct reference artists it booked (log scale vs. the best) |
   | `activity` | its events with at least one reference artist (log scale) |
   | `recency` | 1 if the last such event is within a year (or upcoming), 0.5 within two, 0.2 older |
   | `region` | 1 in Europe/MENA, 0.5 unknown, 0 elsewhere |

   Weights are in `config.yaml` (`bookings.weights`). Select a row to see its events and to
   fill its **tracking** (contact, status, sent and follow-up dates, notes).

The data lives in `data/events.csv`, `data/reference_artists.csv` and
`data/booking_tracking.csv`; `label-scout bookings` (also run by `run`) prints the top
promoters and clubs and writes `data/bookings_ranked.csv`.

## Hosting (free)

- **Dashboard**: Streamlit Community Cloud runs `streamlit_app.py` from the `main` branch
  (dependencies from `requirements.txt`, Python 3.12). Keep the app **private**: in the app's
  *Settings > Sharing*, only invite Gisco and his collaborator, since the data includes the
  supporters' Bandcamp usernames.
- **Saving from the dashboard**: the hosted app's disk is wiped on restart, so links and
  tracking are committed to the repository through the GitHub API. Create a fine-grained
  token on GitHub (*Settings > Developer settings > Personal access tokens > Fine-grained*)
  with access to **only this repository** and the permissions **Contents: Read and write**
  and **Actions: Read and write**. Then, in the Streamlit app's *Settings > Secrets*, paste:

  ```toml
  [github]
  token = "github_pat_..."
  repository = "your-account/your-private-repo"
  branch = "main"
  workflow = "update-data.yml"
  ```

  Without these secrets the dashboard still works, but saves to local files, which the
  hosted app loses on restart. If two people save at the same time, the change is re-applied
  on top of the other one instead of overwriting it.
- **Weekly update**: in the private instance, a scheduled GitHub Actions workflow runs
  `label-scout run` every Monday and commits the database and the ranked CSV, and Streamlit
  picks up the new commit by itself. It is not included here, because it would publish the
  collected data: add it only to a **private** repository, with the Discogs token as the
  `DISCOGS_TOKEN` repository secret.
- **Weekly digest**: on the Monday run, the workflow also posts the digest (follow-ups,
  what's new, top labels with their contacts, top promoters and clubs) as a GitHub issue,
  closing the previous one. The accounts in `digest.notify` are mentioned, so GitHub emails
  it to them. `label-scout digest` prints the same text.
- **Trello** (optional): each run syncs every label, promoter and club that has a tracking
  status to the board in `trello.board_id`: one list per status, one card per item, the
  follow-up date as due date (Trello reminders). The sync never deletes cards, and keeps
  what you write below the marker line of a card. Create a Trello API key and token
  (*trello.com/power-ups/admin* > New > API key, then generate a token) and add them as the
  `TRELLO_KEY` and `TRELLO_TOKEN` repository secrets. Without them the step is skipped.
- **CI**: `.github/workflows/ci.yml` runs ruff and the tests on every push.


## How scoring works

Each label gets five components, each between 0 and 1:

| Component | Formula | Meaning |
|---|---|---|
| `fan_overlap` | `log1p(fans) / log1p(max_fans)` | Gisco's supporters also buy this label |
| `scene_activity` | `log1p(scene_releases) / log1p(max_scene_releases)` | Active in his styles and years |
| `openness` | distinct artists / releases (Discogs, else Bandcamp); 0.5 under 3 releases | Releases many different artists, so is open to newcomers |
| `recency` | 1.0 if last release this or last year, 0.5 two years ago or unknown, 0.2 older | Still releasing |
| `region` | 1.0 in a target region, 0.5 unknown, 0.0 elsewhere | Europe / MENA fit |

`score = 100 * sum(weight * component)`, rounded to one decimal, with weights from
`config.yaml` (normalised to sum to 1). Labels are kept only if `fan_overlap >=
min_fan_overlap` **or** `scene_releases >= min_scene_releases`; maxima are computed over the
kept labels. Ties are broken by fan overlap, then name. The dashboard shows the breakdown of
every score.

Details worth knowing:

- **Merging.** A Bandcamp account and a Discogs label are the same label when their
  normalised names match (`Organic Society (2)`, `organicsociety` and `Organic Society
  Records` all give `organicsociety`). Accents are removed but non-Latin scripts are kept.
  Enrichment matches the rest, and `aliases` in `config.yaml` fixes what is left by hand.
- **Demo contacts.** When a label is matched on Discogs, its label page is read too; the
  emails in its contact field fill the `discogs_contact` CSV column and pre-fill the
  dashboard's demo contact. Always double-check them before sending.
- **Enrichment.** The generic Discogs searches only reach the first 500 results of each
  style and year, which big labels dominate. So for every Bandcamp account owned by at least
  `enrichment.min_fans` fans, the tool reads the account's real name and location from one
  of its release pages, finds the matching Discogs label and stores its whole catalogue.
  A Discogs label with exactly the same name is accepted; a looser match (`Resonance Music`
  vs `Resonance (5)`) is accepted only if at least 25% of its releases come from the
  Bandcamp account's country. A wrong or missing match can always be fixed with `aliases`.
- **Scene vs catalogue.** `scene_releases` only counts Discogs releases in the configured
  styles **and** years. Openness, recency and country use the label's whole known catalogue.
- **Country.** Most frequent Discogs release country (ignoring "Worldwide"), else the
  Bandcamp location (`"Bucharest, Romania"` gives Romania).
- **Already released.** Labels in `artist.released_on` are flagged, not removed, and do not
  set the fan-overlap maximum (the seed's own label is owned by nearly every supporter).

## Tuning `config.yaml`

Edit, then run `label-scout score` (offline, instant) to see the effect.

| Section | Key | What it changes |
|---|---|---|
| `artist` | `released_on` | Labels flagged as "already released on" (names or Bandcamp accounts) |
| | `city`, `latest_release`, `links` | Used in pitch emails |
| `bandcamp` | `seed_releases` | Releases whose supporters seed the fan overlap: add other Gisco/Dixmount releases, or releases of reference artists, to get more fans |
| | `extra_fans` | Bandcamp usernames to add by hand |
| | `max_items_per_fan` | Collection items read per fan (300) |
| | `seed_keywords` | Tags accepted for new seeds, besides `discogs.styles` |
| `discogs` | `styles`, `years` | The "scene": what counts as `scene_releases`. Removing `House` / `Tech House` pushes generic house labels down |
| | `max_pages_per_query` | Depth of each search (100 releases per page) |
| | `ignored_labels` | Placeholder labels to skip (`Not On Label (X Self-released)` variants included) |
| `enrichment` | `min_fans` | Enrich accounts owned by at least this many fans (lower = slower, more labels) |
| `regions` | `target`, country lists | Which regions score 1.0; add a country if a label shows up as `other` wrongly |
| `scoring` | `weights` | Importance of each component, e.g. raise `region` to push non-target labels down |
| | `min_fan_overlap`, `min_scene_releases` | Which labels are ranked at all |
| `aliases` | `{bandcamp_account: Discogs name}` | Manual merges when names differ |
| `bookings` | `weights`, `suggestion_labels` | Promoter/club score weights; how many top labels feed the artist suggestions |
| `paths` | `inputs`, `tracking` | Files the dashboard writes (links, tracking) |
| `digest` | `dashboard_url`, `notify` | Link and GitHub accounts mentioned in the weekly digest |
| `trello` | `board_id` | Board synced with the tracking (empty: no sync) |
| `http` | `contact`, `cache_ttl_days` | User-Agent contact and cache lifetime |
| `paths` | | Database, cache and CSV locations (relative to `config.yaml`) |

Invalid values stop the run with a clear message (exit code 1).

## The CSV export (`data/labels_ranked.csv`)

`label-scout score` (and `run`) write a spreadsheet-ready CSV: automatic columns first, then
columns the team fills in by hand (`demo_contact`, `demo_policy`, `status`, `sent_date`,
`follow_up_date`, `notes`), then a `key` column.

**Re-exporting never erases the manual columns.** Before writing, the existing file is read
and manual values are copied back onto the matching label using the `key` column (the
normalised label name), so notes follow a label even if its displayed name changes. A label
that drops out of the ranking but has manual notes is kept at the bottom, without a rank.
Keep the `key` column when editing the file. The file is UTF-8 with a BOM so accents display
correctly in Excel and Google Sheets.

## Data and legal notes

- **Only public data, collected politely.** Bandcamp: public release and fan pages plus the
  JSON endpoint the fan pages themselves use, at most one request every 2 seconds, private
  collections skipped. Discogs: the official API within its documented rate limits. Every
  request identifies the tool and its repository in the User-Agent, and responses are cached
  for 7 days, so one run per week is plenty.
- **Not collected**: Resident Advisor, Beatport, Spotify and SoundCloud (terms of use or API
  restrictions). Nothing is ever posted or emailed to anyone.
- **Personal data.** The database contains the public Bandcamp usernames of Gisco's
  supporters, so `data/` is ignored by git: keep it, and the hosted dashboard, private, and
  do not redistribute the data. The usernames in `tests/fixtures/` are pseudonyms. The
  dashboard shows items and fan counts, not usernames.
- **Your own token** stays in `.env` or in the GitHub secret, never in the code or config.

## Development

```bash
pytest -q                          # no network: real responses are saved in tests/fixtures/
ruff check . && ruff format .      # lint and format (line length 100)
```

```
src/label_scout/
  cli.py            command line
  config.py         config.yaml loading and validation
  http_client.py    PoliteClient: rate limit, retries, disk cache
  models.py         frozen dataclasses
  normalize.py      label_key(), bandcamp_account()
  storage.py        SQLite schema and queries
  collectors/       bandcamp.py, discogs.py, enrich.py, tracked.py (fetch + parse only)
  aggregate.py      raw rows -> one LabelSignals per label
  scoring.py        LabelSignals -> LabelScore
  ranking.py        database -> ranking, dashboard filters
  export.py         CSV with manual-column preservation
  inputs.py         links added from the dashboard (inputs.yaml)
  tracking.py       per-label tracking (data/tracking.csv)
  stores.py         local / GitHub file storage with conflict handling
  github_api.py     GitHub contents API and update workflow
  bookings.py       events and reference artists (files, CSV import)
  booking_scores.py promoter/club ranking, reference artist suggestions
  dashboard_backend.py  dashboard actions without Streamlit (tested)
  dashboard_bookings.py the Bookings tab
  pitch.py          pitch email template and rendering
  seed_check.py     genre check of new seeds (Bandcamp tags)
  followups.py      follow-ups due
  history.py        ranking snapshots and "what's new"
  digest.py         weekly digest (Markdown)
  trello_sync.py    one-way Trello sync
  dashboard.py      Streamlit app (streamlit_app.py is the hosting entry point)
```

If Bandcamp or Discogs change their pages, the parsers log and skip what they cannot read
instead of crashing. Save a fresh response into `tests/fixtures/`, adjust the parser and its
test, and nothing else needs to change.

**Known limits**: a release page only lists a subset of its supporters (21 for the seed
today); some Bandcamp accounts are artists rather than labels (they find no Discogs label);
Discogs searches are capped at `max_pages_per_query` pages.
