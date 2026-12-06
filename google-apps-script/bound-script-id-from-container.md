# Find a Sheet's or Doc's bound Apps Script ID from the file ID alone

**Tool:** Google Apps Script, clasp, gws
**Version:** clasp 3.4.1, gws 0.22.5, Apps Script API v1 (revision 20261106), Drive API v3 (revision 20261123)
**Date:** 2026-12-05

## Problem

You have a Google Sheet or Doc ID (or link) and need the script ID of the Apps
Script project bound to it, for `clasp clone`, the Apps Script API, or an
inventory. Without opening each file and clicking **Extensions → Apps Script**.

No official API does this:

- **Apps Script API.** Every method except `projects.create` and `processes.list`
  needs a `scriptId` you already have. The one link is `Project.parentId`, and it
  only goes script → file (`projects.get(scriptId)`). There's no list or search method:
  `GET /v1/projects` is a 404. `processes.list` returns no script or parent ID,
  and needs the `script.processes` scope, which clasp doesn't request.
- **Drive API.** Bound scripts aren't Drive files. `files.list` with
  `mimeType='application/vnd.google-apps.script'` leaves them out, and so do
  `'<fileId>' in parents`, full-text search and `files.get?fields=*` on the file.
- **`clasp list-scripts`.** It's that same Drive search, so it prints
  `No script files found.` for bound scripts.

## Root cause

**Extensions → Apps Script** calls no API. The editor page loads with this
value built in:

```
"maestro_script_editor_uri":"https://script.google.com/a/<domain>/macros/u/0/start?mid=<one-time token>&uiv=2"
```

The menu opens that address. `script.google.com` swaps the `mid` for the bound
project and redirects to `…/d/<scriptId>/edit`. `mid` changes on every page
load, so you can't build it from the file ID.

Each half accepts a different OAuth login:

| Request | clasp token (`script.projects`, `drive.file`, `drive.metadata.readonly`, …) | gws token (`spreadsheets`, `documents`, `drive.file`) | No auth |
|---|---|---|---|
| `docs.google.com/spreadsheets/d/<id>/edit` | 302 → sign-in page | **200, page includes `maestro_script_editor_uri`** | 302 → sign-in page |
| `script.google.com/macros/u/0/start?mid=…` (plain form) | **302 → `/u/0/d/<scriptId>/edit`** | not tried | 302 → `/u/0/create?mid=…` |
| `script.google.com/a/<domain>/macros/u/0/start?mid=…` (as given on the page) | 404 | not tried | not tried |
| `start?mid=<raw file ID>` (also `id=`, `docid=`, `containerId=`) | 302 → `google.com/script/start` | not tried | 302 → `google.com/script/start` |

So: gws's token gets the `mid`, clasp's token turns it into the script ID, and you
read the ID from the redirect's `Location` header **without following it**.
`emtoken` (from the page's `docs-mae-xt` value) wasn't needed.

Also tried, all dead ends: the dashboard's `batchexecute?rpcids=kGFage` RPC with
an OAuth token. It returns the same error `[3]` with or without a token, and the
dashboard page itself (`/home`) redirects a token to the public marketing page.

## Fix

Use [`find-bound-script/find_bound_script.py`](find-bound-script/find_bound_script.py):
Python standard library only, read-only.

1. Sign in to both CLIs on the machine:
   ```sh
   clasp login
   OAUTHLIB_INSECURE_TRANSPORT=1 gws auth login --scopes \
     https://www.googleapis.com/auth/spreadsheets,https://www.googleapis.com/auth/documents,https://www.googleapis.com/auth/drive.file
   ```
2. Run it with IDs or links:
   ```sh
   python3 find_bound_script.py "https://docs.google.com/spreadsheets/d/<id>/edit"
   python3 find_bound_script.py -f ids.txt --csv > bound-scripts.csv
   ```
   ```json
   {
     "<fileId>": {
       "fileId": "<fileId>",
       "name": "My sheet",
       "containerType": "sheet",
       "scriptId": "<scriptId>",
       "title": "My script",
       "verified": true,
       "status": "found"
     }
   }
   ```
3. What it does for each file:
   1. Drive `files.get` (clasp token) checks that the file exists, that you can
      see it, and that it's a Sheet or Doc.
   2. It loads the editor page (gws token) and pulls out `maestro_script_editor_uri`,
      rewriting `/a/<domain>/macros/` to `/macros/`.
   3. It requests that address (clasp token) **without following the redirect**
      and takes the script ID from `Location`.
   4. Apps Script `projects.get(scriptId)` checks that `parentId == fileId`,
      giving `"verified": true`.

Statuses: `found`, `found_unverified`, `no_bound_script`, `not_found_or_no_access`,
`unsupported_type`, `page_format_changed`, `mid_rejected`, `error`, `invalid_input`.
Exit codes: `0` if every file was answered, `1` if some failed, `2` if a login is
missing or rejected, `3` if `--selftest` failed.

To detect when Google changes the route, copy `selftest.example.json` to
`selftest.json` with a known Sheet/script pair and run `--selftest`.

Offline tests for the parsing logic: `python3 -m unittest -v`.

## Notes

- **Unofficial.** Steps 2 and 3 use internal pages that can change without notice.
  Every answer is still checked with the official `projects.get`.
- **It doesn't create anything.** The tool never follows a redirect and refuses
  to request any `script.google.com` address containing `create`. Without auth,
  `start` points at `/create`, which suggests a file with no script reports
  `no_bound_script` and isn't given a new project. **Not yet confirmed against a
  real file with no script.**
- **Tested on Sheets only.** Docs follow the same code path
  (`/document/d/<id>/edit`) but haven't been tested. Slides and Forms aren't
  supported: gws would need the `presentations`/`forms` scopes.
- **Access.** It only works for files the signed-in account can open.
- **Several bound projects.** If a file has more than one (possible via
  `projects.create` with `parentId`), you get the one the menu opens.
- **Long-term,** have each bound script write `ScriptApp.getScriptId()` to the
  file's developer metadata (`DOCUMENT` visibility), so the official Sheets
  API can read it back.
- **Doing it by hand:** Extensions → Apps Script, then copy the ID from the
  address (`/projects/<scriptId>/edit`) or from Project Settings → Script ID.
