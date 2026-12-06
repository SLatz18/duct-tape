#!/usr/bin/env python3
"""Find the Apps Script project bound to a Google Sheet or Doc, from its ID or link.

UNOFFICIAL. Google has no API for container -> bound script. This tool uses two
internal web pages, then confirms every answer with the official Apps Script API:

  0. Drive files.get (clasp login)      -> the file exists, you can see it, and its type.
  1. Editor page (gws login)            -> docs.google.com/<type>/d/<id>/edit carries a
                                           one-time "mid" token for the script editor.
  2. script.google.com/macros/start     -> answers with a redirect naming the bound
     (clasp login)                         script. The redirect is NEVER followed, and the
                                           tool refuses to request any "create" address,
                                           so a file without a script is reported, not
                                           given a new one.
  3. Apps Script projects.get           -> parentId must equal the file ID ("verified").

Read-only. Needs `gws auth login` (spreadsheets + documents scopes) and `clasp login`.

Limits:
  * Sheets and Docs only (Slides/Forms need scopes these logins don't have).
  * Only files the signed-in account can open.
  * If a file has several bound projects (possible via the API), Google's menu,
    and so this tool, returns the one the editor opens.
  * Internal pages can change: run --selftest to check the route still works.

Usage:
  find_bound_script.py ID_OR_LINK [...]       JSON map to stdout, progress to stderr
  find_bound_script.py -f ids.txt             one ID or link per line, # comments ok
  find_bound_script.py --csv ...              CSV instead of JSON
  find_bound_script.py --selftest             check against the pair in selftest.json
Exit codes: 0 every file answered (found / no_bound_script), 1 some files failed,
            2 a login is missing or rejected, 3 selftest failed.
"""
import argparse, concurrent.futures as cf, csv, json, os, random, re, subprocess, sys, threading, time
import urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
      "(KHTML, like Gecko) Version/18.0 Safari/605.1.15")
TIMEOUT = 30
RETRY_CODES = {429, 500, 502, 503, 504}
ID_RE = r"[A-Za-z0-9_-]{25,}"

KINDS = {  # Drive mimeType -> editor path
    "application/vnd.google-apps.spreadsheet": ("sheet", "spreadsheets"),
    "application/vnd.google-apps.document": ("doc", "document"),
}
NEEDED_GWS_SCOPES = {"https://www.googleapis.com/auth/spreadsheets",
                     "https://www.googleapis.com/auth/documents"}


class AuthError(Exception):
    """A login is missing, expired or rejected. Stops the whole run."""


# ----------------------------------------------------------------- parsing (pure, unit-tested)

def parse_id(s):
    """Accept a bare ID or any Google Docs/Sheets/Drive link; return the file ID or None."""
    s = s.strip()
    m = re.search(r"/d/(" + ID_RE + ")", s) or re.search(r"[?&]id=(" + ID_RE + ")", s)
    if m:
        return m.group(1)
    return s if re.fullmatch(ID_RE, s) else None


def extract_start(html):
    """From an editor page, return (start_uri, emtoken) or (None, None)."""
    m = re.search(r'"maestro_script_editor_uri":"((?:[^"\\]|\\.)+)"', html)
    if not m:
        return None, None
    uri = json.loads('"' + m.group(1) + '"')
    t = re.search(r'"docs-mae-xt":"([^"]+)"', html)
    return uri, (t.group(1) if t else None)


def normalize_start(uri):
    """Use the plain /macros/ form: the org form (/a/<domain>/macros/) 404s with a token."""
    uri = re.sub(r"^https://script\.google\.com/a/[^/]+/macros/", "https://script.google.com/macros/", uri)
    if not uri.startswith("https://script.google.com/macros/") or "/start?" not in uri:
        raise ValueError("unexpected start address shape")
    return uri


def with_emtoken(uri, emtoken):
    if not emtoken or "emtoken=" in uri:
        return uri
    return uri + "&emtoken=" + urllib.parse.quote(emtoken, safe="")


def classify_location(loc):
    """Map the start redirect to (status, script_id)."""
    m = re.search(r"script\.google\.com/(?:[^?#]*/)?(?:d|projects)/(" + ID_RE + r")(?:/|$|\?)", loc)
    if m and "/create" not in loc.split("?")[0]:
        return "found", m.group(1)
    if re.search(r"script\.google\.com/(?:[^?]*/)?create\b", loc):
        return "no_bound_script", None
    if "accounts.google.com" in loc:
        return "clasp_login_rejected", None
    if "google.com/script/start" in loc:
        return "mid_rejected", None
    return "unexpected_redirect", None


# ----------------------------------------------------------------- auth

def _refresh(client_id, client_secret, refresh_token):
    data = urllib.parse.urlencode({"client_id": client_id, "client_secret": client_secret,
                                   "refresh_token": refresh_token, "grant_type": "refresh_token"}).encode()
    try:
        with urllib.request.urlopen("https://oauth2.googleapis.com/token", data, timeout=TIMEOUT) as r:
            return json.load(r)["access_token"]
    except urllib.error.HTTPError as e:
        raise AuthError(f"token refresh failed (HTTP {e.code})") from None


class Token:
    """Lazily refreshed access token; refresh() is safe across threads."""

    def __init__(self, name, loader):
        self.name, self._loader, self._tok, self._lock = name, loader, None, threading.Lock()

    def get(self):
        with self._lock:
            if self._tok is None:
                self._tok = self._loader()
            return self._tok

    def refresh(self):
        with self._lock:
            self._tok = self._loader()
            return self._tok


def load_gws():
    try:
        out = subprocess.run(["gws", "auth", "export", "--unmasked"], capture_output=True, text=True,
                             timeout=TIMEOUT).stdout
        c = json.loads(out[out.index("{"):])
        return _refresh(c["client_id"], c["client_secret"], c["refresh_token"])
    except AuthError as e:
        raise AuthError(f"gws: {e}. Run: gws auth login") from None
    except (FileNotFoundError, ValueError, KeyError, subprocess.SubprocessError):
        raise AuthError("gws is not signed in. Run: gws auth login (with spreadsheets,documents scopes)") from None


def load_clasp():
    try:
        t = json.load(open(os.path.expanduser("~/.clasprc.json")))["tokens"]["default"]
        return _refresh(t["client_id"], t["client_secret"], t["refresh_token"])
    except AuthError as e:
        raise AuthError(f"clasp: {e}. Run: clasp login") from None
    except (OSError, ValueError, KeyError):
        raise AuthError("clasp is not signed in. Run: clasp login") from None


def check_scopes(tok, needed, who):
    with urllib.request.urlopen("https://oauth2.googleapis.com/tokeninfo?access_token=" + tok,
                                timeout=TIMEOUT) as r:
        have = set(json.load(r).get("scope", "").split())
    missing = needed - have
    if missing:
        raise AuthError(f"{who} login lacks scopes: {', '.join(sorted(missing))}")


# ----------------------------------------------------------------- http

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def http_get(url, token):
    """GET without following redirects; retries transient failures; re-auths once on 401."""
    if re.search(r"script\.google\.com/.*\bcreate\b", url.split("?")[0]):
        raise RuntimeError("refusing to request a create address")  # hard safety guard
    for attempt in range(5):
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token.get(), "User-Agent": UA})
        try:
            with _OPENER.open(req, timeout=TIMEOUT) as r:
                return r.status, r.headers.get("Location", ""), r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            code, loc = e.code, e.headers.get("Location", "")
            body = e.read().decode("utf-8", "replace")
            if code == 401 and attempt == 0:
                token.refresh()
                continue
            if code in RETRY_CODES and attempt < 4:
                time.sleep(min(30, 2 ** attempt + random.random()))
                continue
            return code, loc, body
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt < 4:
                time.sleep(min(30, 2 ** attempt + random.random()))
                continue
            raise


# ----------------------------------------------------------------- lookup

def lookup(file_id, gws, clasp):
    res = {"fileId": file_id}

    # 0. Drive metadata: existence, access, type
    code, _, body = http_get("https://www.googleapis.com/drive/v3/files/" + file_id +
                             "?fields=name,mimeType,trashed&supportsAllDrives=true", clasp)
    if code == 404:
        return dict(res, status="not_found_or_no_access")
    if code != 200:
        return dict(res, status="error", detail=f"Drive files.get HTTP {code}")
    meta = json.loads(body)
    res["name"] = meta.get("name")
    kind = KINDS.get(meta.get("mimeType"))
    if not kind:
        return dict(res, status="unsupported_type", detail=meta.get("mimeType"))
    res["containerType"], path = kind

    # 1 + 2. Editor page -> start address -> redirect (one retry with a fresh mid + emtoken)
    status = None
    for attempt in range(2):
        code, loc, html = http_get(f"https://docs.google.com/{path}/d/{file_id}/edit", gws)
        if code in (301, 302, 303, 307) and "accounts.google.com" in loc:
            raise AuthError("gws login was rejected by the editor page. Run: gws auth login")
        if code in (403, 404):
            return dict(res, status="not_found_or_no_access", detail=f"editor page HTTP {code}")
        if code != 200:
            return dict(res, status="error", detail=f"editor page HTTP {code}")
        uri, emtoken = extract_start(html)
        if not uri:
            return dict(res, status="page_format_changed",
                        detail="editor page has no maestro_script_editor_uri; Google changed the page")
        try:
            start = normalize_start(uri)
        except ValueError:
            return dict(res, status="page_format_changed", detail="start address has an unexpected shape")
        if attempt:
            start = with_emtoken(start, emtoken)
        code, loc, _ = http_get(start, clasp)
        status, sid = classify_location(loc) if code in (301, 302, 303, 307) else ("error", None)
        if status == "clasp_login_rejected":
            raise AuthError("clasp login was rejected by script.google.com. Run: clasp login")
        if status != "mid_rejected":
            break
    if status != "found":
        detail = None if status == "no_bound_script" else \
            f"start answered HTTP {code} -> {re.sub(r'mid=[^&]+', 'mid=…', loc)[:120]}"
        return dict(res, status=status, **({"detail": detail} if detail else {}))

    # 3. Official confirmation
    res["scriptId"] = sid
    code, _, body = http_get("https://script.googleapis.com/v1/projects/" + sid, clasp)
    p = json.loads(body) if code == 200 else {}
    res["title"] = p.get("title")
    res["verified"] = p.get("parentId") == file_id
    res["status"] = "found" if res["verified"] else "found_unverified"
    if not res["verified"]:
        res["detail"] = (f"projects.get HTTP {code}" if code != 200 else f"parentId is {p.get('parentId')}")
    return res


def run(ids, workers):
    gws, clasp = Token("gws", load_gws), Token("clasp", load_clasp)
    check_scopes(gws.get(), NEEDED_GWS_SCOPES, "gws")
    check_scopes(clasp.get(), {"https://www.googleapis.com/auth/script.projects",
                               "https://www.googleapis.com/auth/drive.metadata.readonly"}, "clasp")
    out = {}

    def one(fid):
        time.sleep(random.random() * 0.3)  # spread requests a little
        try:
            return fid, lookup(fid, gws, clasp)
        except AuthError:
            raise
        except Exception as e:  # one bad file never stops the run
            return fid, {"fileId": fid, "status": "error", "detail": repr(e)[:200]}

    with cf.ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for fid, r in ex.map(one, ids):
            out[fid] = r
            print(f"{fid}  {r['status']}  {r.get('scriptId', '')}", file=sys.stderr)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("ids", nargs="*", help="file IDs or Sheet/Doc links")
    ap.add_argument("-f", "--file", help="file with one ID or link per line")
    ap.add_argument("--csv", action="store_true", help="CSV output")
    ap.add_argument("--workers", type=int, default=4, help="parallel lookups (default 4)")
    ap.add_argument("--selftest", action="store_true", help="check the route against selftest.json")
    a = ap.parse_args(argv)

    if a.selftest:
        st = json.load(open(os.path.join(HERE, "selftest.json")))
        a.ids = [st["fileId"]]
    raw = list(a.ids)
    if a.file:
        raw += [l for l in open(a.file).read().splitlines() if l.strip() and not l.lstrip().startswith("#")]
    ids, bad = [], []
    for s in raw:
        fid = parse_id(s)
        (ids if fid else bad).append(fid or s)
    ids = list(dict.fromkeys(ids))  # de-duplicate, keep order
    if not ids and not bad:
        ap.error("give at least one ID or link")

    try:
        out = run(ids, a.workers) if ids else {}
    except AuthError as e:
        print(f"Login problem: {e}", file=sys.stderr)
        return 2
    for s in bad:
        out[s] = {"fileId": None, "input": s, "status": "invalid_input"}

    if a.selftest:
        r = out[st["fileId"]]
        ok = r.get("status") == "found" and r.get("scriptId") == st["scriptId"]
        print(("SELFTEST OK: route still works" if ok else f"SELFTEST FAILED: {json.dumps(r)}"), file=sys.stderr)
        return 0 if ok else 3

    if a.csv:
        w = csv.writer(sys.stdout)
        w.writerow(["fileId", "name", "containerType", "status", "scriptId", "title", "verified", "detail"])
        for r in out.values():
            w.writerow([r.get(k, "") for k in ("fileId", "name", "containerType", "status", "scriptId",
                                               "title", "verified", "detail")])
    else:
        print(json.dumps(out, indent=2))
    good = {"found", "no_bound_script"}
    return 0 if all(r["status"] in good for r in out.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
