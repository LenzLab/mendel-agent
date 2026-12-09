# Datasets: rules for bringing data into a project (for agents)

Every piece of data in the project has a **dataset card**: a Markdown file
under `datasets/` with YAML front matter. Months from now, the card is how
anyone (the researcher, a reviewer, you) knows where a number came from. Write
it as if the person reading it can't ask you.

## When to make a card

- The researcher **gives you data** ("here's the CTD export", a file appears, a
  path on a shared drive): card with `kind: provided`.
- The researcher **asks for data** ("get NOAA SST for the Gulf of Alaska"):
  make the card **before fetching**, with `status: requested`. Set
  `status: fetching` while downloading, `available` when it's done, `failed`
  (with the reason in the Log) if it can't be had. Requests never vanish.
- **You derive data** (cleaned, merged, subset, model output saved to disk):
  card with `kind: derived`, `derived_from: [parent ids]`, and `source.method`
  pointing at the notebook that made it.
- mendel **warns that a cell read a file with no card**: it has written a TODO
  card (`status: todo`). Tell the researcher, and fill it in with them when
  there's a natural pause. Don't invent its history.

Don't make cards for scratch files, figures, or caches.

## Making one

```
mendel datasets new noaa-sst-goa --kind external --title "NOAA OISST v2.1, Gulf of Alaska" \
    --source-url https://www.ncei.noaa.gov/... [--storage linked] [--files 'sst_*.nc']
```

This writes a card with every field stubbed. Then edit the card file directly
to fill it in. Layout:

- A folder of files: `datasets/ID/dataset.md` next to them. With no `files:`
  field, the card describes everything in its folder (subfolders with their own
  card excepted). Files can have any names; describe them under *Contents*.
- Data stored elsewhere (`linked`) or fetched on demand: `datasets/ID.md`, with
  `files:` listing absolute paths/globs or URLs, or `files: []` for an API.
- Relative `files:` paths are relative to the card. Globs work (`raw/**/*.csv`).

## What to record

Required (cards without these are flagged incomplete):

| Field | |
|---|---|
| `id`, `title` | kebab-case id; a title a person would recognize |
| `status` | requested, fetching, available, failed, withdrawn, todo |
| `kind` | provided, external, derived |
| `storage` | repo, local, linked, on-demand (see below) |
| `source.type` | url, api, database, instrument, researcher, publication |
| `added_by` | **the researcher** who supplied or asked for it. Never guess: `mendel datasets researcher` says who it is; if unknown, ask them and save it with `mendel datasets researcher "NAME"`. Not "Claude". |
| `added_at` | when it was supplied or requested (ISO 8601 with timezone) |
| `accessed_at` | when the data was actually downloaded or received (once `available`) |
| `source.url` or `source.citation` | for external data |
| `derived_from` | for derived data |

What else matters depends on the source. Record what would be needed to get
**the same data again**:

- **Web downloads / APIs**: the exact URL or endpoint, the full query
  (`source.query`: area, dates, variables, filters, units), the dataset
  version or release, and the script/notebook/command that fetched it
  (`source.method`). APIs change: the query is the provenance.
- **Databases / catalogues** (GenBank, GBIF, OBIS, NCBI SRA…): accession
  numbers or the search, and the database release if it has one. GBIF-style
  downloads come with a DOI: record it.
- **Publications / supplements**: full citation, DOI, and which table, figure or
  supplement file. If values were transcribed by hand, say so in Caveats.
- **Instruments / field data** the researcher provides: instrument and model,
  calibration date, who collected it, where and when (cruise, station, site),
  and the processing already applied.
- **Licenses and terms**: `source.license`. If a source states none, write
  `unknown` and tell the researcher: *"this source has no stated license;
  check before publishing or sharing."* Note citation or acknowledgement
  requirements in the body.
- **Sensitive data**: set `sensitivity: restricted` for personal data,
  embargoed or unpublished data from other groups, permit-bound data, or
  precise locations of protected species, and ask the researcher before
  committing or sharing it.

The Markdown body: *Description* (what and why: which question it serves),
*Contents* (columns/variables with units, coverage, resolution, missing-value
codes; what each file is), *Caveats* (gaps, flags, surprises), *Log* (dated
lines: requested, downloaded, problems, re-fetched).

## Where the data goes (the 15 MB rule)

Look at the **total size of the dataset** before downloading or copying: HTTP
`Content-Length` (`curl -sI`), the API's metadata, or `du -sh` on a local path.

- **Under 15 MB**: store it next to the card in `datasets/` (`storage: repo`).
  No need to ask.
- **15 MB or more, or size unknown**: **ask the researcher before downloading
  or copying.** Offer:
  - **repo**: copy into `datasets/` and commit it (the team needs it everywhere);
  - **local**: copy into `datasets/` but keep it out of git (mendel adds it to
    `datasets/.gitignore`; others re-fetch it from the card);
  - **linked**: leave it where it is (shared drive, external disk, bucket) and
    point at it with absolute paths;
  - **on-demand**: don't download now; the card says how to fetch it.

  Say the size, and your suggestion: usually `local` for public data that can be
  re-downloaded, `linked` for data already on a lab drive. Record their choice
  in `storage:` and a Log line. If they choose `repo` for 15 MB or more, also set
  `storage_confirmed: true`.

## After the data arrives

1. Check it's complete: expected number of files, sizes non-zero, files open,
   row counts / date ranges match the request. Note gaps in Caveats.
2. Set `status: available` and `accessed_at`.
3. Run `mendel datasets check --update ID`: records the file count, sizes and
   checksums in the card's `inventory`, so later changes are noticed.
4. Fill in *Contents* from the data itself (columns, units, ranges).
5. Tell the researcher in a sentence or two: what you got, from where, any
   caveats, where it's stored. `mendel show --dataset ID` opens the card on
   their screen.

## Rules

- **Never modify raw data in place.** Cleaning makes a new derived dataset.
- Load data in notebooks from the paths the card lists, so the link is visible.
- Don't delete a dataset someone used; set `status: withdrawn` and say why.
- `mendel datasets check` before saying data work is done; fix what it finds or
  tell the researcher what's left.

## Data already in the project

`mendel datasets adopt` drafts TODO cards for data files in `data/`, `raw/`,
`input/`, `inputs/` and `datasets/` that have no card (or the folders you
name), one card per folder, pointing at where the files are. Nothing moves. Go
through them with the researcher.
