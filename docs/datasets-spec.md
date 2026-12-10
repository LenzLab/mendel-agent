# Datasets module: spec (draft for review)

Status: BUILT 2026-12-09 (v0.2.0). Code: `mendel/datasets.py`, routes in `mendel/server.py`,
`mendel datasets` in `mendel/cli.py`, agent guide `mendel/agent/DATASETS.md`, tests `tests/test_datasets.py`.

## Goal

Every piece of data that enters a project gets a **dataset card**: a Markdown
file in `datasets/` that records where the data came from, when it was obtained,
who added it, and what it is. The workbench shows these cards in a **Datasets**
section of the left sidebar, next to the notebooks.

Two moments create a card:

1. **The researcher provides data** ("here's our CTD export", drops files in the
   project, points at a shared drive path).
2. **The researcher asks for external data** ("get the NOAA SST for the Gulf of
   Alaska, 2015 to 2020"). The agent creates the card *when the request is made*
   (status `requested`), then fills it in when the data arrives (status
   `available`). A request that can't be met stays visible instead of vanishing.

The agent learns the rules from a guide shipped in this repo and installed by
`mendel init` (see [How the agent knows](#how-the-agent-knows)).

## On disk

The card is the dataset. The data it describes can be in three places, or nowhere:

```
datasets/
  usgs-streamflow-api.md            # card only: the data is an endpoint, fetched on demand
  ctd-2024-cruise/                  # card + a folder of custom-named files it describes
    dataset.md
    station_A1_cast03.csv
    station_B4_cast01.csv
    notes_from_ship.txt
  noaa-sst-goa-2015-2020.md         # card pointing at data stored outside the project
  derived/
    ctd-2024-cleaned/
      dataset.md                    # derived data has a card too, pointing at its parents
      ctd_clean.parquet
```

- `datasets/` is read **recursively**. A dataset is any `*.md` file under it
  whose front matter has `mendel: dataset`. Other `.md` files (notes, READMEs)
  are ignored, so researchers can keep their own docs there. Cards can be named
  anything; `dataset.md` is just the convention for a folder.
- **Which files a card describes** is set by its `files:` field. Each entry is a
  path or glob, relative to the card (`*.csv`, `raw/**`), or an absolute path /
  URL for data stored elsewhere (`/Volumes/labshare/sst/*.nc`,
  `s3://bucket/prefix/`). If a card named `dataset.md` has no `files:` field, it
  describes every file in its folder and below, apart from folders with a card of
  their own. A card with `files: []` describes no local files (an API, a
  database, data fetched on demand); its `source` says how to get the data.
- Files under `datasets/` that no card describes are **unregistered** and are
  flagged in the UI and by `mendel datasets check`.
- Raw data is **never edited in place**. Cleaning or transforming produces a new
  dataset (usually under `derived/`) whose card lists `derived_from` and the
  notebook that made it.

### Where the data is stored

Decided by size (the total for the dataset):

- **Under 15 MB:** stored next to the card in `datasets/` and committed with the
  repo. No need to ask.
- **15 MB or more:** the agent **asks the researcher** before downloading or
  copying, offering:
  - `repo`: copy into `datasets/` and commit it (fine for medium files the
    team needs everywhere);
  - `local`: copy into `datasets/` but gitignore it (the card is committed; others
    re-fetch from `source`);
  - `linked`: leave it where it is (shared drive, external disk, cloud bucket)
    and point at it with absolute paths/URLs;
  - `on-demand`: don't download now; record how to fetch it, and fetch in notebooks.

  If the size isn't known before downloading, the agent checks first (HTTP
  `Content-Length`, an API's metadata, `du` on a local path), and asks if it can't.

The choice goes in the card's `storage:` field. For `local`, `mendel datasets`
adds the files to `datasets/.gitignore` itself.

### Card format

YAML front matter for the facts the tools need to read; a Markdown body for
everything a person should read.

```markdown
---
mendel: dataset
id: noaa-sst-goa-2015-2020          # unique, kebab-case; defaults to the file/folder name
title: NOAA OISST v2.1, Gulf of Alaska, 2015–2020
status: available                   # requested | fetching | available | failed | withdrawn | todo
kind: external                      # provided | external | derived
storage: linked                     # repo | local | linked | on-demand

source:
  type: url                         # url | api | database | instrument | researcher | publication
  url: https://www.ncei.noaa.gov/data/sea-surface-temperature-optimum-interpolation/v2.1/
  query: "lat 50..62, lon -165..-135, daily, 2015-01-01..2020-12-31"   # exactly what was asked for
  provider: NOAA NCEI
  version: v2.1                     # dataset version / release, if the source has one
  citation: "Huang et al. (2021), J. Climate, doi:10.1175/JCLI-D-20-0166.1"
  doi: 10.25921/RE9P-PT57
  license: Public domain (US Gov)
  method: notebooks/fetch_sst.ipynb # script, notebook or command that fetched it

added_by: A. Researcher             # the researcher who supplied or asked for it
added_at: 2026-12-09T14:02:00-08:00
accessed_at: 2026-12-09T14:10:31-08:00   # when the data was downloaded / received

files:
  - path: /Volumes/labshare/sst/sst_*.nc
    format: netCDF4

inventory:                          # written by `mendel datasets check --update ID`; changes are flagged
  count: 6
  bytes: 412338112
  checked_at: '2026-12-09T14:12:02-08:00'
  sha256: {/Volumes/labshare/sst/sst_2015.nc: 9f2c…, …}   # keys relative to the card when below it

derived_from: []                    # ids of parent datasets (for kind: derived)
sensitivity: public                 # public | internal | restricted (personal / embargoed / permit-bound)
tags: [temperature, satellite, gulf-of-alaska]
---

## Description
What it is, in a sentence or two, and why we got it (which question it serves).

## Contents
Variables / columns with units, spatial and temporal coverage, resolution, CRS,
missing-value conventions. For a folder of files: what each file (or naming
pattern) is.

## Caveats
Known problems, gaps, quality flags, things that surprised us.

## Log
- 2026-12-09 requested by A. Researcher for the copepod habitat comparison.
- 2026-12-09 412 MB, so asked where to store it: linked on labshare.
- 2026-12-09 downloaded 6 files (agent).
```

**Required** (cards missing these show as *incomplete*): `id`, `title`, `status`,
`kind`, `storage`, `source.type`, `added_by`, `added_at`; once `available`, also
`accessed_at` and `files` (may be `[]` for `on-demand`); for external data,
`source.url` or `source.citation`. Everything else is recommended; the guide says
when each matters.

If a `repo` dataset is 15 MB or more, the card is flagged until it has
`storage_confirmed: true` (set once the researcher has agreed).

**Who is the researcher?** `added_by` must be a real person, never guessed.
Mendel reads it from `.mendel/config.toml` (`researcher = "..."`), falling back
to `git config user.name`; if neither is set, the agent asks once and offers to
save it.

## Data used without a card

If a notebook reads data that has no card, Mendel **warns, and records a TODO**
rather than refusing:

- `mendel add`/`edit` scan the cell's source for paths to existing data files
  (and URLs) that no card describes, and print
  `mendel: warning: station_C2.csv is not in a dataset; recorded a TODO`.
- The TODO is a stub card with `status: todo` (created by
  `mendel datasets new --todo`), holding the path, the notebook/cell that used
  it, and the date. It appears in the sidebar under **To induct**.
- The agent tells the researcher and, when there's a natural pause, offers to
  complete the card with them (source, who, when).
- `mendel datasets check` scans all notebooks the same way, for reads that
  happened outside the CLI.

## In the workbench

- The sidebar gets collapsible sections: **Notebooks** (as today) and
  **Datasets**, a tree mirroring `datasets/`, with **To induct** at the top
  when there are TODO cards. Each entry shows title and a status badge, plus a
  warning dot if the card is incomplete, a file is missing, or a checksum
  doesn't match.
- Clicking a dataset opens a **dataset view** in the main pane: a metadata panel
  (source with link, accessed, added by, license, storage, files with sizes), the
  rendered Markdown body, and a preview of a file (first rows of a
  CSV/TSV/Parquet, variables of a netCDF, otherwise size and type). For a folder,
  the file list is clickable to switch the preview.
- v0 is **read-only** in the browser; cards are edited by the agent or in any
  text editor. The watcher picks up changes and the sidebar updates live, as it
  does for notebooks.
- An "Open in notebook" button inserts a loading cell into the current notebook.

## API and CLI

REST (same server, documented at `/docs`):

| Route | |
|---|---|
| `GET /api/datasets` | all cards: front matter + problems (incomplete, missing files, unregistered files, TODOs) |
| `GET /api/datasets/{path}` | one card: front matter, Markdown body, resolved file list, preview |

CLI (`new`, `check` and `adopt` work without the server):

```
mendel datasets ls                              # id, status, title, problems
mendel datasets show ID                         # print the card and its problems
mendel datasets new ID --kind external --title "..." [--source-url URL] [--storage linked]
                                                # writes a card (status: requested) with all fields stubbed
mendel datasets new ID --todo --path FILE       # a TODO card for data used without a card
mendel datasets check [ID] [--update] [--strict]  # validate cards (--strict: exit 1 on problems), find unregistered files and uncarded reads;
                                                # --update records count, sizes, checksums (inventory)
mendel datasets researcher [NAME]               # show / save who the researcher is (for added_by)
mendel datasets adopt [PATH ...]                # draft TODO cards for data already in a project
mendel show --dataset ID                        # open it on the researcher's screen
```

`new` gives the agent a correct skeleton every time, and `check` turns
"did the agent remember everything?" into a mechanical check instead of a hope.

`adopt` is for projects that had data before this feature (CopepodAI). It scans
the project (or the given paths) for data files, groups them by folder, and
writes a TODO card per group into `datasets/`, with `storage: linked` pointing
at where the files already are, and sizes and dates filled in. Nothing is moved.
The agent then completes the cards with the researcher.

## How the agent knows

Three layers, from always-on to on-demand:

1. **A trigger in `AGENTS.md` (always in context).** `mendel init` already puts
   `.mendel/AGENTS.md` into every session via the `@import` in `CLAUDE.md`. We
   add a short section, roughly: *"Whenever the researcher gives you data or asks
   you to get data, register it as a dataset before (or while) you use it. Read
   `.mendel/DATASETS.md` first. If `mendel` warns that data has no card, tell the
   researcher."* It is short because this file is loaded every session.
2. **The full guide, `mendel/agent/DATASETS.md` → `.mendel/DATASETS.md`.** The
   expertise lives here: the card format, which fields matter for which kind of
   source (APIs: the exact query; papers: the citation and table/figure number;
   instruments: instrument, calibration, operator; anything with people or
   locations of protected species: `sensitivity`), the 15 MB rule and how to ask
   about storage, recording license and terms of use, checking that a download is
   complete, not modifying raw data, registering derived data, and what to say to
   the researcher (e.g. *"this source has no stated license; check before
   publishing"*). Read only when relevant, so it can be long. `mendel init`
   installs and upgrades it like `AGENTS.md`.
3. **Tools that make the right thing easy and the wrong thing visible.**
   `mendel datasets new`/`check`, the uncarded-data warning, the badges in the
   UI that the researcher sees too, and the `SessionStart` hook printing a
   one-line summary when there's something to do
   (`mendel: 2 datasets incomplete, 1 to induct; run mendel datasets check`), so
   the agent raises it at the start of the next session.

## Upgrade guide (new, applies to every feature from now on)

Upgrading today replaces the agent files, but nobody tells the researcher what's
new or what to set up. Add an upgrade guide:

- **`mendel/agent/UPGRADING.md` → `.mendel/UPGRADING.md`**, one section per
  release, newest first. Each section says what's new in plain language for the
  researcher, and lists any setup steps for the agent to walk them through.
- **`mendel init` notices the version jump.** The old `.mendel/AGENTS.md`
  already carries a `mendel-agent vX.Y.Z` stamp. When init upgrades a project
  from vA to vB, it prints the UPGRADING sections between them and records them
  as pending in `.mendel/upgrade-notes.json`.
- **The `SessionStart` hook** prints pending notes once: *"Mendel was upgraded
  to vB. Read `.mendel/UPGRADING.md` (sections after vA), explain what's new to
  the researcher, and offer the setup steps."* The agent clears them with
  `mendel check-update --ack`.
- **Rule for this repo:** every feature PR adds an entry to
  `mendel/agent/UPGRADING.md` (recorded in this repo's `CLAUDE.md`).

The entry for this feature, roughly:

> **Datasets.** The workbench now keeps a card for every dataset in `datasets/`:
> where it came from, when, and who added it. *Setup:* tell the agent your name
> for `added_by` (saved in `.mendel/config.toml`), then run
> `mendel datasets adopt` to draft cards for the data you already have, and fill
> them in together.

## Out of scope for v0

Editing cards in the browser, automatic fetching from known catalogues, data
versioning / DVC / large-file storage, access control, a `mendel.load("id")`
helper in kernels, provenance stamps on notebook cells that read datasets.

## Decisions from review

- Card describes files via `files:` (any names, globs, external paths) or none at all.
- Data can live anywhere; `storage:` records where. One `added_by` field.
- Storage threshold: **15 MB for the whole dataset**; at or above it, ask the researcher.
- Uncarded data: warn and create a `todo` card; never refuse. Cell-source path
  scanning is accepted as a v0 heuristic, with `mendel datasets check` as backstop.
- `adopt` scans only common data folders (`data/`, `raw/`, `datasets/`, `input/`)
  for common data types (csv, tsv, xlsx, parquet, nc, h5, json…), plus any paths given.
- The agent's rules live in a guide file, `.mendel/DATASETS.md`.
- Every feature adds an entry to `mendel/agent/UPGRADING.md`.
