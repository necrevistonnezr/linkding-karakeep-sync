# linkding ↔ Karakeep Sync

Syncs [linkding](https://github.com/sissbruecker/linkding) and
[Karakeep](https://github.com/karakeep-app/karakeep): bookmarks, tags and
**every** stored SingleFile HTML archive — active and archived alike.

Two modes:

| Command | Direction | Purpose |
|---|---|---|
| `ldkk sync` | linkding → Karakeep | **Initial import.** linkding is the source of truth; nothing is deleted in Karakeep. |
| `ldkk mirror` | linkding ↔ Karakeep | **Ongoing sync**, once everything is across. Both directions. |

The order matters: run `sync` until everything is in Karakeep, then use only
`mirror`. The mirror refuses to create bookmarks in bulk by accident (see
`--max-new`).

---

## What gets synced

| linkding | Karakeep | `sync` | `mirror` |
|---|---|---|---|
| `url` | `content.url` | → | matching key, never changed |
| `title` (else `website_title`) | `title` | → | ↔ |
| `notes` | `note` | → | ↔ |
| `description` | `content.description` | → | → (best effort) |
| `date_added` | `createdAt` | → | – |
| `tag_names` | tags | → additive only | ↔ including removals |
| `is_archived` | `archived` | → | ↔ |
| assets (`text/html`) | `precrawledArchive` + `userUploaded` | → all versions | ↔ |
| assets (other files) | `userUploaded` | → | → |
| – | `summary` | – | → opt-in, see `--summaries` |

Not synced (no counterpart in the Karakeep API): `unread`, `shared`,
`web_archive_snapshot_url`.

Every mirrored field maps **1:1** by design. linkding's `description` and
`notes` are deliberately *not* merged into one Karakeep field — a merge cannot
be undone when writing back. In both systems `description` is the site's own
summary and `notes`/`note` is the hand-written text.

### Attached files

Every file linkding holds against a bookmark is synced, not just the HTML
archives — a PDF, image or video you attached by hand goes across as a
`userUploaded` attachment on the Karakeep bookmark. Attach one to a bookmark
that is already synced, run the sync again, and it lands on the existing
Karakeep bookmark rather than creating a new one.

Karakeep accepts HTML, PDF, GIF/JPEG/PNG/WebP and MP4/WebM/MKV. Anything else
(a `.docx`, say) is reported as skipped and listed by `ldkk status` instead of
failing the run.

### SingleFile archives

linkding stores any number of HTML archives per bookmark: those from the
[SingleFile browser extension](https://linkding.link/archiving/#using-the-singlefile-browser-extension)
(`asset_type: upload`) and those linkding captures itself with the SingleFile
CLI (`asset_type: snapshot`). Both are synced.

* The **newest** HTML archive is attached as `precrawledArchive`. That is the
  one Karakeep renders in its reader view, and it also stops Karakeep's crawler
  from fetching the live URL at all: title, description and readable content
  come straight out of the SingleFile capture. Dead links keep working as a
  result.
* **Older** versions are attached as `userUploaded`. That is the only asset type
  whose filename Karakeep displays in the attachment list, so the versions stay
  distinguishable by the leading date: `2024-03-15_article_ld1234.html`.
* When a **newer** version turns up on a later run it is promoted to the
  rendered archive. The previous one is preserved as a plain attachment first,
  because Karakeep's replace operation deletes the old asset.

The `_ld<id>` suffix in the filename is the reconciliation key: it is how a
re-run knows what is already across, even with no local state database. Archives
going the other way carry a `kk_<id>__` prefix for the same reason, which is also
what stops them from being sent back where they came from.

### Tags

`sync` only ever **adds** tags, never removes them. That protects tags created
inside Karakeep (AI-generated ones in particular). A tag removed in linkding
therefore stays in Karakeep.

`mirror` reconciles the tag set in both directions: what is added on one side is
added on the other, what is removed on one side disappears on the other. That
includes the tags Karakeep's AI generates — they travel to linkding like any
other tag.

Karakeep records per tag whether a human or its AI attached it (`attachedBy`),
so `--no-ai-tags` can keep them out of linkding. That also makes them invisible
to the merge, which means the mirror can then never remove one either.

Note that `sync` (the one-way import) never removes a tag in either mode, so it
cannot clobber AI tags.

### AI summaries

Karakeep can generate a summary per bookmark. linkding has no field for it, so
`--summaries` appends it to the linkding note behind a marker:

```
my own note

<!-- ldkk:summary -->
**Karakeep summary**

...the generated text...
```

Everything from the marker onwards is managed by the sync: it is refreshed when
the summary changes, removed again when you drop `--summaries`, and kept out of
the note merge entirely — so it can never be mistaken for something you typed
and bounced back into Karakeep's note. Off by default, because it writes into a
field you own.

---

## Requirements

* Python ≥ 3.10
* A linkding API token: *Settings → Integrations → REST API*
* A Karakeep API token: *Settings → API Keys*, with read/write scope for
  bookmarks, tags and assets
* Enough headroom in `MAX_ASSET_SIZE_MB` on the Karakeep instance (default: 50).
  SingleFile archives are often several MB; anything above the limit is rejected
  with HTTP 413. Under Cloudron the variable is set in the app settings.

## Installation

```bash
git clone https://github.com/necrevistonnezr/linkding-karakeep-sync.git
```

```bash
cd linkding-karakeep-sync && python3 -m venv .venv && .venv/bin/pip install -e .
```

Or with `uv`:

```bash
uv venv && uv pip install -e .
```

## Configuration

```bash
cp .env.example .env
```

Then fill in `.env` (the file is git-ignored):

```
LINKDING_URL=https://linkding.example.com
LINKDING_TOKEN=...
KARAKEEP_URL=https://karakeep.example.com
KARAKEEP_TOKEN=...
```

Every value can also be set as a real environment variable, which takes
precedence over `.env`.

---

## The one-way import: `ldkk sync`

Check connectivity and tokens:

```bash
.venv/bin/python -m ldkk check
```

Dry run — shows what would happen, writes nothing:

```bash
.venv/bin/python -m ldkk sync --dry-run --limit 20
```

First real run on a handful of bookmarks:

```bash
.venv/bin/python -m ldkk sync --limit 5
```

Full import:

```bash
.venv/bin/python -m ldkk sync
```

Inspect the local state database, including skipped archives:

```bash
.venv/bin/python -m ldkk status
```

### Options

| Option | Effect |
|---|---|
| `--dry-run` | Write nothing, just report |
| `--limit N` | Stop after N bookmarks |
| `--only active\|archived\|both` | Restrict to one section (default: `both`) |
| `--archive-mode all\|latest\|none` | Every archive version (default), only the newest, or none |
| `--modified-since 2026-01-01T00:00:00Z` | Only bookmarks modified since then |
| `--max-asset-mb 40` | Skip larger archives instead of failing on a 413 |
| `--fail-fast` | Abort on the first failure instead of carrying on |
| `--log-level DEBUG` | Verbose output |

### Repeatability

The sync is idempotent and interruptible. A second run creates nothing twice and
re-uploads nothing. After Ctrl-C, just run the same command again.

`state.sqlite3` is a cache, not the source of truth — deleting it makes the sync
slower, not wrong: bookmarks are found again through Karakeep's `check-url`, and
archives through the `_ld<id>` marker in the filename.

For ongoing use an incremental run is enough, e.g. daily via cron:

```bash
cd /path/to/linkding-karakeep-sync && .venv/bin/python -m ldkk sync --modified-since "$(date -u -v-2d +%Y-%m-%dT%H:%M:%SZ)"
```

A full run without `--modified-since` is fine too, just slower, because every
bookmark is checked against Karakeep once.

---

## The two-way sync: `ldkk mirror`

Check what would happen first — the dry run writes nothing:

```bash
.venv/bin/python -m ldkk mirror --dry-run
```

Then for real:

```bash
.venv/bin/python -m ldkk mirror
```

### How it decides what goes where

Timestamps are no good for this: Karakeep's crawler rewrites records on its own,
and linkding updates `date_modified` as soon as an asset is uploaded. Instead the
mirror remembers, per bookmark, the values both sides last agreed on and compares
against those (a three-way merge):

| Changed since the last run | Result |
|---|---|
| linkding only | written to Karakeep |
| Karakeep only | written to linkding |
| both, to the same value | nothing to do |
| **both, differently** | **conflict: both sides left untouched, reported at the end** |

The very first time a pair is merged there is no common ancestor yet. Then: if a
text field is empty on one side, the filled side wins (taking a value over a
blank cannot destroy anything). If both are filled and differ, it is a conflict.
This does not apply to `archived` — `false` means "not archived", not "unknown".

A reported conflict stays until you resolve it on one side; until then it is
reported again on every run.

### What the mirror never does

* **Delete.** If a bookmark disappears on one side it stays on the other and is
  merely listed.
* **Guess on conflicts.** See above.
* **Create in bulk.** If a run would create more than `--max-new` bookmarks
  (default: 50) it aborts. That is the guard against starting `mirror` before the
  initial import has finished. If the number is correct, pass `--max-new <n>`.

### Duplicate URLs

linkding keeps `/path` and `/path/` apart and even allows exact duplicates —
Karakeep folds both into one. Several linkding entries can therefore point at the
same Karakeep bookmark. Only the entry with the lowest linkding id is mirrored;
the others show up under "skipped". Otherwise they would overwrite each other on
every run.

### Options

| Option | Effect |
|---|---|
| `--dry-run` | Write nothing, just report |
| `--max-new N` | Abort if more than N bookmarks would be created (default: 50) |
| `--no-archives` | Bookmarks, metadata and tags only, no attached files |
| `--no-ai-tags` | Keep Karakeep's AI tags out of linkding (and never remove them) |
| `--summaries` | Append Karakeep's AI summary to the linkding note |
| `--max-asset-mb` | Skip larger archives |
| `--fail-fast` | Abort on the first failure |

---

## What the first run triggers on the Karakeep side

For every new bookmark Karakeep queues a crawl job — but with
`crawlPriority: low` and, because the archive is handed over at creation time,
**without** any network access to the original page. Karakeep parses the
SingleFile capture instead. Depending on the number of bookmarks the job queue
can still be busy for a while; that continues in the background long after the
script has finished.

## Limits and failure modes

* **HTTP 413** — archive larger than `MAX_ASSET_SIZE_MB` on the Karakeep side.
  Either raise it there or skip cleanly with `--max-asset-mb`; skipped archives
  are then listed by `ldkk status`.
  Note that the size linkding reports in its API (`file_size`) is the
  **compressed** on-disk size. A snapshot reported as 1.8 MB can be 3.1 MB
  uncompressed — and that is what the sync sends to Karakeep. `--max-asset-mb`
  therefore applies after the download, to the real size.
* **Failed bookmarks** do not stop a run. A summary is printed at the end and the
  exit code is `1`.
* **Renaming in Karakeep**: if an archive's filename is changed in Karakeep the
  `_ld<id>` marker is lost and the next run uploads that version again.
* **Deleted linkding bookmarks** are not deleted in Karakeep.

## Development

```bash
.venv/bin/pip install -e ".[dev]" && .venv/bin/python -m pytest -q
```

The tests run against in-memory doubles of both APIs (`tests/conftest.py`) that
also reproduce the quirks the sync depends on — that Karakeep deletes the old
asset when replacing one, that `source: "import"` returns an existing bookmark
untouched instead of unarchiving it, and that linkding's `PATCH tag_names`
replaces the whole set.

### Layout

```
ldkk/
  __main__.py   CLI
  config.py     .env + environment variables
  linkding.py   linkding REST client
  karakeep.py   Karakeep v1 client
  mapping.py    field mapping, shared by both modes
  merge.py      three-way merge
  state.py      SQLite state (a cache, rebuildable)
  sync.py       one-way import
  mirror.py     two-way sync
  util.py       retries, logging, filename scheme
```

---

## Changelog

Format per [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), versioning
per [SemVer](https://semver.org/).

### [1.2.0] – 2026-08-02

#### Added

* Every file linkding holds against a bookmark is synced, not just HTML
  archives: PDFs, images and videos attached by hand go across as `userUploaded`
  attachments, and attaching one to an already-synced bookmark adds it to the
  existing Karakeep bookmark. Types Karakeep will not take are reported as
  skipped instead of failing the run.
* Karakeep's AI-generated tags now travel to linkding like any other tag.
  `--no-ai-tags` restores the previous behaviour, which also stops the mirror
  from ever removing one.
* `--summaries` appends Karakeep's AI summary to the linkding note behind a
  marker. The block is refreshed as the summary changes, removed again when the
  flag is dropped, and stripped before the note merge so it can never bounce
  back into Karakeep's note. Off by default.

#### Fixed

* A bookmark whose URL turns out to be a PDF or an image is converted by
  Karakeep's crawler to type `asset`, moving the address from `url` to
  `sourceUrl`. The mirror only looked at `url`, so those bookmarks were reported
  as deleted in Karakeep and would have been re-created on the next run.

### [1.1.0] – 2026-08-01

Two-way sync as `ldkk mirror`.

#### Added

* `ldkk mirror`: bidirectional sync of bookmarks, metadata, tags and SingleFile
  archives. `ldkk sync` remains the one-way initial import.
* Three-way merge against the last agreed-on values rather than timestamps —
  those are useless here because both systems touch records without the user
  doing anything.
* Conflicts are reported and leave both sides untouched; deletions are reported
  and never mirrored.
* Tags reconcile in both directions, including removals. Tags attached by
  Karakeep's AI (`attachedBy: ai`) are exempt.
* Bookmarks created in Karakeep, and SingleFile archives stored there
  (`precrawledArchive`), travel to linkding. Screenshots, banner images and the
  crawler's own HTML extraction stay out of it.
* `--max-new` aborts before a run can create bookmarks in bulk unintentionally.

#### Changed

* **Field mapping.** `description` and `notes` are no longer folded together into
  Karakeep's `note`. It is now `notes ↔ note` and
  `description → content.description`. A fold cannot be undone when writing back.
  The first `mirror` run recognises the old folded form and repairs it: the note
  is reset to `notes`, and the text moves into `content.description` where
  Karakeep has none of its own, so it does not disappear from either side.

#### Fixed

* Several linkding bookmarks pointing at the same Karakeep one (`/path` vs
  `/path/`, or outright duplicates) were overwriting each other's title and note
  on every `sync` run. The lowest linkding id now wins and the rest are reported.
* `mirror --dry-run` reported zero for every creation and update, including the
  number the `--max-new` guard exists to protect.

### [1.0.1] – 2026-08-01

Fixes from the first run against the live instances.

#### Fixed

* The file extension is now derived from the content type rather than the display
  name. linkding calls its own captures "HTML snapshot from 01.08.2026" — the
  trailing year was previously read as the extension, and archives landed in
  Karakeep as `….2026`.
* An archive above the size limit was downloaded from linkding twice (once while
  preparing the bookmark and again in the asset pass) and counted as skipped
  twice.
* `--state`, `--env-file` and `--log-level` now work on either side of the
  subcommand. They were silently discarded when given after `sync`.

### [1.0.0] – 2026-08-01

First version.

#### Added

* One-way sync linkding → Karakeep for bookmarks, tags and SingleFile archives.
* Active and archived bookmarks are both captured and land in the matching
  section in Karakeep.
* Every stored HTML archive version per bookmark is transferred; the newest is
  rendered as the `precrawledArchive`, older ones are preserved as named
  attachments.
* Archives are handed over when the bookmark is created, so Karakeep's crawler
  never has to fetch the original page.
* Idempotent, interruptible runs: reconciliation through Karakeep's `check-url`
  and through the `_ld<id>` marker in the filename, backed by a SQLite state
  database.
* Promotion of newer archive versions on subsequent runs, preserving the previous
  version before Karakeep's destructive replace.
* CLI with `check`, `sync` and `status`; `--dry-run`, `--limit`, `--only`,
  `--archive-mode`, `--modified-since`, `--max-asset-mb`, `--fail-fast`.
* Retries with exponential backoff for 429/5xx and network errors.
* Archives above the size limit are skipped and logged instead of aborting the
  run.
