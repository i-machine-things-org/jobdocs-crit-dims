# Crit Dims — private JobDocs plugin

Finds Critical Dimension checklist sheets for a drawing/part number and
links them into the matching **open** job folder(s), using whichever link
type (hard/symbolic/copy) is already configured in JobDocs' own Settings >
Advanced Settings — default **hard link**. Private, single-user tool — not
part of the public [JobDocs](https://github.com/i-machine-things-org/JobDocs)
repo, and not published anywhere JobDocs itself gets distributed.

Follows the same "external plugin" convention the now-retired Report Fixer
used (see JobDocs' `.claude/CLAUDE.md` Rule 3b): loaded at runtime from the
`plugins/` folder next to the installed `JobDocs.exe`, never merged into
JobDocs itself.

## What it does

1. Click **Scan** in the **Crit Dims** tab — leave **Job #** blank to scan
   every open job, or type a specific job number to scope the scan to just
   that one (matched against the job number only, not drawings/customer/
   description, so it behaves like an actual lookup rather than a general
   search).
2. It asks JobBOSS which jobs are currently **Active** (same query JobDocs'
   own Search tab uses for "Active Jobs Only").
3. It pulls the matching open job(s) from the local job index (job number,
   drawings, folder path).
4. It lists every file in your configured Crit Dim Checklists folder.
5. It suggests a match wherever a job's own job number or a drawing on it
   is a substring of a checklist's filename, and shows them all in the
   panel at the bottom of the tab — one row per (job, checklist file) pair,
   with a **Status** column (`not linked` / `already linked` / `exists
   (different file)`) and nothing linked yet.
6. Rows that are `not linked` come pre-checked. Review the list (type in
   **Filter** to narrow it by job/customer/filename, double-click or
   right-click a row to open that job's folder), then click **Link
   Checked** to actually create the links for whatever's still checked —
   hard link by default, or whatever `link_type` is configured.

It also does a best-effort annotation of the built-in Search tab: a drawing
that already has a checklist on file gets `[CD]` appended in Strict-Format
search results. **This only covers Strict Format search** — "Search All
Folders" mode walks the filesystem directly and never goes through the code
path this plugin patches, so it isn't annotated there. Fixing that for real
would mean a change in the JobDocs repo itself, not a plugin — out of scope
here.

## Setup

1. Copy this entire folder into JobDocs' `plugins/` directory, next to
   `JobDocs.exe` (so the final path is `...\JobDocs\plugins\jobdocs-crit-dims\`).
2. Launch JobDocs. A **Crit Dims** tab appears.
3. In that tab, click **Browse…** and point it at your Crit Dim Checklists
   folder. This is saved to `crit_dims_settings.json`, right next to
   `module.py` in this plugin's own folder — **never** committed to this
   repo (gitignored) and never written into JobDocs' own `settings.json`.
4. Make sure JobBOSS DB settings are already configured in JobDocs'
   Settings → Advanced Settings (this plugin reuses that connection; it
   doesn't ask for its own).

### Link type

This plugin reads JobDocs' own `link_type` setting (Settings → Advanced
Settings) — the same one `add_to_job`/`job`/`quote` already use — rather
than forcing one. Default is **hard link**, which needs no special
privilege and works for any file already on the same drive as the job
folder. If that setting is switched to **symbolic**, Windows needs either
**Developer Mode** enabled (Settings → Privacy & Security → For
developers) or JobDocs running elevated; without one of those, every link
attempt reports `failed` in the results table —
`crit_dims_logic.link_one()` catches the `OSError` and reports it as a
status rather than crashing, but nothing gets linked.

## Development

`crit_dims_logic.py` has no JobDocs or Qt imports — it's pure Python,
testable on its own:

```bash
pip install pytest
pytest tests/
```

`module.py` is the thin `BaseModule`/Qt wrapper around that logic and is
not unit tested directly (same reasoning as the retired Report Fixer
plugin's `jobboss_reports.py`/`module.py` split) — it only runs inside a
real JobDocs process, where `core.base_module`, `core.search_index`, and
`shared.*` are on the path.

## Known limitations (quick-and-dirty, by design)

- Search-tab annotation only covers Strict Format search (see above).
- No de-duplication across scans beyond "don't overwrite an existing file
  and recognize an already-correct link" — re-scanning/re-linking is safe
  (idempotent) for hard links and symlinks; a plain copy can't be verified
  as "the same content" without re-reading both files, so with
  `link_type: copy` a dest that already exists always shows `exists
  (different file)` rather than guessing it's fine to skip.
- A job with a short/generic job number or drawing name can pick up a
  checklist filename match that isn't actually meant for it — substring
  matching has no notion of "exact" or "intended." Review the suggestions
  panel before clicking Link Checked, especially anything you didn't
  expect.
- Scanning is a snapshot: it doesn't re-run itself when jobs open/close or
  checklists are added — click Scan Active Jobs again for a fresh pass.
