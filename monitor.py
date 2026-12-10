#!/usr/bin/env python3
"""
GIWA Chain update monitor.

Watches:
  * the GitHub org (new repos, commits, new branches, tags, releases)
  * the docs site (new / removed / changed pages)
and posts a short summary of every change to a Telegram group.

State is kept in ./state so each run only reports what is new.
Standard library only - no pip install needed.
"""

import difflib
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html.parser import HTMLParser

# --------------------------------------------------------------------------
# Configuration (override any of these with environment variables)
# --------------------------------------------------------------------------
GITHUB_ORG = os.environ.get("GITHUB_ORG", "giwa-io")
DOCS_ROOT = os.environ.get("DOCS_ROOT", "https://docs.giwa.io/giwa-chain/en").rstrip("/")
GITHUB_API = os.environ.get("GITHUB_API", "https://api.github.com").rstrip("/")
TELEGRAM_API = os.environ.get("TELEGRAM_API", "https://api.telegram.org").rstrip("/")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
STATE_DIR = os.environ.get("STATE_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "state"))
# Words that mark an alert as high priority.
HOT_KEYWORDS = [k.strip().lower() for k in os.environ.get("HOT_KEYWORDS", "mainnet").split(",") if k.strip()]
# Send a "still alive" message this often (days). 0 disables it.
# Other projects' repos where GIWA changes show up first (e.g. Optimism upgrade tasks).
UPSTREAM_REPOS = [r.strip() for r in os.environ.get(
    "UPSTREAM_REPOS",
    "ethereum-optimism/superchain-ops,ethereum-optimism/superchain-registry,"
    "ethereum-optimism/optimism,ethereum-lists/chains").split(",") if r.strip()]
UPSTREAM_KEYWORD = os.environ.get("UPSTREAM_KEYWORD", "giwa").lower()
HEARTBEAT_DAYS = float(os.environ.get("HEARTBEAT_DAYS", "7"))
# Alert when the docs site has failed this many runs in a row.
DOCS_FAIL_ALERT_AFTER = int(os.environ.get("DOCS_FAIL_ALERT_AFTER", "6"))
MAX_DOC_PAGES = int(os.environ.get("MAX_DOC_PAGES", "500"))
# Stop the docs scan after this many seconds so a slow site never blocks the run.
DOCS_TIME_BUDGET = float(os.environ.get("DOCS_TIME_BUDGET", "180"))

USER_AGENT = "giwa-updates-monitor/1.0"
TIMEOUT = 30


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------
class HttpError(Exception):
    def __init__(self, status, url, body=""):
        super().__init__(f"HTTP {status} for {url}")
        self.status = status
        self.body = body


def http_get(url, headers=None, retries=2, timeout=TIMEOUT):
    h = {"User-Agent": USER_AGENT}
    h.update(headers or {})
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.headers.get("Content-Type", ""), r.read()
        except urllib.error.HTTPError as e:
            if e.code in (404, 410, 401, 403, 409, 422):
                raise HttpError(e.code, url, e.read()[:500])
            last = HttpError(e.code, url)
        except Exception as e:  # network errors, timeouts
            last = e
        time.sleep(2 * (attempt + 1))
    raise last


# ETags let GitHub answer "304 Not Modified", which costs no rate limit.
# New ETags are only kept once the check that fetched them succeeded.
ETAGS, PENDING_ETAGS = {}, {}


def gh(path, params=None, conditional=False):
    """GET from the GitHub API. With conditional=True, returns None if unchanged since last run."""
    url = f"{GITHUB_API}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    if conditional and url in ETAGS:
        headers["If-None-Match"] = ETAGS[url]
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                if conditional and r.headers.get("ETag"):
                    PENDING_ETAGS[url] = r.headers["ETag"]
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 304:
                return None
            if e.code in (404, 410, 401, 409, 422) or (e.code == 403 and attempt == 2):
                raise HttpError(e.code, url, e.read()[:500])
            if e.code not in (403, 429) and e.code < 500:
                raise HttpError(e.code, url, e.read()[:500])
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt == 2:
                raise
        time.sleep(3 * (attempt + 1))
    raise HttpError(0, url)


def gh_paged(path, params=None, max_pages=5):
    out = []
    params = dict(params or {})
    params["per_page"] = 100
    for page in range(1, max_pages + 1):
        params["page"] = page
        items = gh(path, params)
        out.extend(items)
        if len(items) < 100:
            break
    return out


# --------------------------------------------------------------------------
# Telegram
# --------------------------------------------------------------------------
def esc(s):
    return html.escape(str(s or ""), quote=False)


def link(url, text):
    return f'<a href="{html.escape(url, quote=True)}">{esc(text)}</a>'


def send_telegram(text):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        log("---- (no Telegram credentials; printing message) ----\n" + text + "\n")
        return
    url = f"{TELEGRAM_API}/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
    }).encode()
    for attempt in range(4):
        req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                r.read()
            time.sleep(1.1)  # stay under Telegram's per-chat rate limit
            return
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")
            if e.code == 429:
                try:
                    wait = json.loads(body)["parameters"]["retry_after"]
                except Exception:
                    wait = 5
                time.sleep(wait + 1)
                continue
            raise RuntimeError(f"Telegram error {e.code}: {body}")
        except Exception:
            if attempt == 3:
                raise
            time.sleep(3)
    raise RuntimeError("Telegram: too many retries")


def send_messages(messages):
    """Send each alert as its own message, split anything over Telegram's limit."""
    for m in messages:
        while len(m) > 4000:
            cut = m.rfind("\n", 0, 4000)
            cut = cut if cut > 1000 else 4000
            send_telegram(m[:cut])
            m = m[cut:]
        if m.strip():
            send_telegram(m)


def is_hot(*texts):
    blob = " ".join(t or "" for t in texts).lower()
    return any(k in blob for k in HOT_KEYWORDS)


def header(emoji, title, hot):
    prefix = "🔥 <b>MAINNET-RELATED</b>\n" if hot else ""
    return f"{prefix}{emoji} <b>{esc(title)}</b>"


def short(s, n=160):
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------
STATE_FILE = os.path.join(STATE_DIR, "state.json")
DOCS_SNAP_DIR = os.path.join(STATE_DIR, "docs")


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def save_state(state):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(tmp, STATE_FILE)


def snap_path(url):
    return os.path.join(DOCS_SNAP_DIR, hashlib.sha1(url.encode()).hexdigest()[:16] + ".md")


# --------------------------------------------------------------------------
# GitHub monitoring
# --------------------------------------------------------------------------
def summarize_compare(org, repo, old, new):
    """Return text lines describing commits/files between two SHAs."""
    lines, hot_text = [], []
    try:
        c = gh(f"/repos/{org}/{repo}/compare/{old}...{new}")
    except Exception as e:
        log(f"compare failed for {repo}: {e}")
        return [f"History rewritten / force-pushed (now at <code>{new[:7]}</code>)"], "", None
    commits = c.get("commits", [])
    files = c.get("files", []) or []
    total = c.get("total_commits", len(commits))
    adds = sum(f.get("additions", 0) for f in files)
    dels = sum(f.get("deletions", 0) for f in files)
    lines.append(f"<b>{total}</b> new commit(s) · {len(files)} file(s) · <code>+{adds} −{dels}</code>")
    lines.append("")
    lines.append("<b>Commits:</b>")
    for cm in commits[-10:][::-1]:
        msg = cm["commit"]["message"]
        hot_text.append(msg)
        author = (cm.get("author") or {}).get("login") or cm["commit"]["author"]["name"]
        lines.append(f"• {link(cm['html_url'], cm['sha'][:7])} {esc(short(msg.splitlines()[0], 120))} — <i>{esc(author)}</i>")
    if total > 10:
        lines.append(f"  …and {total - 10} more")
    if files:
        lines.append("")
        lines.append("<b>Files changed:</b>")
        icon = {"added": "🆕", "removed": "🗑", "renamed": "↪️", "modified": "✏️"}
        for f in files[:15]:
            hot_text.append(f["filename"])
            hot_text.append(f.get("patch", "") or "")
            lines.append(f"{icon.get(f.get('status'), '✏️')} <code>{esc(f['filename'])}</code> (+{f.get('additions', 0)} −{f.get('deletions', 0)})")
        if len(files) > 15:
            lines.append(f"  …and {len(files) - 15} more files")
            hot_text.extend(f["filename"] for f in files[15:])
    return lines, "\n".join(hot_text), c.get("html_url")


def check_github(state, first_run):
    org = GITHUB_ORG
    msgs = []
    gstate = state.setdefault("github", {})
    old_repos = gstate.setdefault("repos", {})

    repos = gh(f"/orgs/{org}/repos", {"type": "public", "per_page": 100}, conditional=True)
    if repos is None:  # nothing pushed anywhere in the org since last run
        repos = [{"name": n, "html_url": f"https://github.com/{org}/{n}", "pushed_at": v.get("pushed_at"),
                  "default_branch": v.get("default_branch")} for n, v in old_repos.items()]
    seen = set()
    for r in repos:
        name = r["name"]
        seen.add(name)
        rs = old_repos.get(name)
        is_new_repo = rs is None
        if is_new_repo:
            rs = old_repos[name] = {"releases": [], "tags": [], "branches": {}, "pushed_at": None}
        if r.get("default_branch"):
            rs["default_branch"] = r["default_branch"]
        if is_new_repo:
            if not first_run:
                hot = is_hot(name, r.get("description"))
                msgs.append("\n".join([
                    header("🆕", f"New GitHub repo: {org}/{name}", hot),
                    "",
                    esc(r.get("description") or "(no description)"),
                    f"Language: {esc(r.get('language') or '-')}" + (" · fork" if r.get("fork") else ""),
                    "",
                    link(r["html_url"], "Open repo"),
                ]))

        # ---- Releases (checked every run; edits don't change pushed_at) ----
        try:
            releases = gh(f"/repos/{org}/{name}/releases", {"per_page": 20}, conditional=True)
        except HttpError:
            releases = []
        releases = releases or []
        known = set(rs["releases"])
        for rel in reversed(releases):
            if rel["id"] in known:
                continue
            rs["releases"].append(rel["id"])
            if first_run or is_new_repo:
                continue
            body = rel.get("body") or ""
            hot = is_hot(rel.get("name"), rel.get("tag_name"), body)
            kind = "Pre-release" if rel.get("prerelease") else "Release"
            notes = body.strip()
            if len(notes) > 1500:
                notes = notes[:1500] + "\n…"
            msgs.append("\n".join([
                header("🚀", f"New {kind}: {org}/{name} {rel.get('tag_name')}", hot),
                esc(rel.get("name") or ""),
                "",
                f"<b>Release notes:</b>\n{esc(notes) if notes else '(none)'}",
                "",
                link(rel["html_url"], "Open release"),
            ]))
        rs["releases"] = rs["releases"][-200:]

        if r.get("pushed_at") == rs.get("pushed_at") and not is_new_repo:
            continue  # nothing pushed since last time
        rs["pushed_at"] = r.get("pushed_at")

        # ---- Branches (incl. default branch head) ----
        try:
            branches = {b["name"]: b["commit"]["sha"] for b in gh_paged(f"/repos/{org}/{name}/branches")}
        except HttpError as e:
            log(f"branches failed for {name}: {e}")
            continue
        old_br = rs.get("branches", {})
        default = r.get("default_branch")
        if not first_run and not is_new_repo:
            for br, sha in branches.items():
                old_sha = old_br.get(br)
                if old_sha == sha:
                    continue
                url_branch = f"{r['html_url']}/tree/{urllib.parse.quote(br)}"
                if old_sha is None:
                    # New branch: show the commits it has on top of the default branch.
                    base = old_br.get(default) or branches.get(default)
                    if base and base != sha:
                        summary, hot_text, cmp_url = summarize_compare(org, name, base, sha)
                    else:
                        summary, hot_text, cmp_url = [f"Points at <code>{sha[:7]}</code>"], "", None
                    msgs.append("\n".join([
                        header("🌿", f"New branch in {org}/{name}: {br}", is_hot(br, hot_text)),
                        "",
                        *summary,
                        "",
                        link(cmp_url or url_branch, "View changes"),
                    ]))
                else:
                    summary, hot_text, cmp_url = summarize_compare(org, name, old_sha, sha)
                    hot = is_hot(br, hot_text)
                    msgs.append("\n".join([
                        header("📝", f"New commits: {org}/{name} ({br})", hot),
                        "",
                        *summary,
                        "",
                        link(cmp_url or url_branch, "View full diff"),
                    ]))
            for br in old_br:
                if br not in branches and not first_run:
                    msgs.append(header("✂️", f"Branch deleted in {org}/{name}: {br}", is_hot(br)))
        rs["branches"] = branches

        # ---- Tags ----
        try:
            tags = [t["name"] for t in gh_paged(f"/repos/{org}/{name}/tags", max_pages=3)]
        except HttpError:
            tags = []
        old_tags = set(rs.get("tags", []))
        release_tags = {rel.get("tag_name") for rel in releases}
        if not first_run and not is_new_repo:
            for t in tags:
                if t not in old_tags and t not in release_tags:
                    msgs.append("\n".join([
                        header("🏷", f"New tag: {org}/{name} {t}", is_hot(t)),
                        "",
                        link(f"{r['html_url']}/releases/tag/{urllib.parse.quote(t)}", "Open tag"),
                    ]))
        rs["tags"] = tags

    for name in list(old_repos):
        if name not in seen:
            if not first_run:
                msgs.append(header("⚠️", f"Repo removed or made private: {org}/{name}", False))
            del old_repos[name]
    log(f"GitHub: {len(repos)} repos checked, {len(msgs)} alert(s)")
    return msgs


# --------------------------------------------------------------------------
# Docs monitoring
# --------------------------------------------------------------------------
class TextExtractor(HTMLParser):
    """Very small HTML -> text converter (used only if .md export is unavailable)."""
    SKIP = {"script", "style", "noscript", "svg", "nav", "header", "footer", "aside", "button"}
    BLOCK = {"p", "div", "li", "tr", "br", "section", "article", "pre", "table", "ul", "ol"}

    def __init__(self):
        super().__init__()
        self.out, self.skip, self.links = [], 0, []
        self.in_main = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a" and a.get("href"):
            self.links.append(a["href"])
        if tag in self.SKIP:
            self.skip += 1
        if tag in self.BLOCK:
            self.out.append("\n")
        if re.fullmatch(r"h[1-6]", tag):
            self.out.append("\n" + "#" * int(tag[1]) + " ")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        if tag in self.BLOCK or re.fullmatch(r"h[1-6]", tag):
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def normalize(text):
    lines = [l.rstrip() for l in text.replace("\r", "").split("\n")]
    out, blank = [], False
    for l in lines:
        if re.match(r"^\s*(Last updated|Was this helpful)", l, re.I):
            continue
        if not l.strip():
            if not blank and out:
                out.append("")
            blank = True
            continue
        blank = False
        out.append(l)
    return "\n".join(out).strip() + "\n"


def in_scope(url):
    u = url.split("#")[0].split("?")[0].rstrip("/")
    return u == DOCS_ROOT or u.startswith(DOCS_ROOT + "/")


def clean_url(url):
    return url.split("#")[0].split("?")[0].rstrip("/")


def sitemap_urls():
    parsed = urllib.parse.urlparse(DOCS_ROOT)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    candidates = [f"{DOCS_ROOT}/sitemap.xml", f"{DOCS_ROOT}/sitemap-pages.xml", f"{origin}/sitemap.xml"]
    found, visited = set(), set()

    def walk(url, depth):
        if url in visited or depth > 3:
            return
        visited.add(url)
        try:
            _, _, body = http_get(url, retries=1, timeout=15)
            root = ET.fromstring(body)
        except Exception as e:
            log(f"sitemap {url}: {e}")
            return
        ns = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
        if root.tag.endswith("sitemapindex"):
            for loc in root.iter(f"{ns}loc"):
                child = (loc.text or "").strip()
                # only follow sub-sitemaps that could contain our pages
                if child and (in_scope(child.rsplit("/", 1)[0]) or child.startswith(origin + "/sitemap") or DOCS_ROOT in child):
                    walk(child, depth + 1)
        else:
            for loc in root.iter(f"{ns}loc"):
                u = (loc.text or "").strip()
                if u and in_scope(u):
                    found.add(clean_url(u))

    for c in candidates:
        walk(c, 0)
        if found:
            break
    return found


def fetch_page(url):
    """Return (text, links). Prefer the GitBook markdown export (<url>.md)."""
    try:
        status, ctype, body = http_get(url + ".md", retries=0, timeout=15)
        text = body.decode("utf-8", "replace")
        if status == 200 and "html" not in ctype.lower() and not text.lstrip().lower().startswith(("<!doctype", "<html")):
            links = re.findall(r"\]\((https?://[^)\s]+|/[^)\s]*)\)", text)
            return normalize(text), links
    except Exception:
        pass
    _, _, body = http_get(url, retries=1, timeout=15)
    p = TextExtractor()
    p.feed(body.decode("utf-8", "replace"))
    return normalize("".join(p.out)), p.links


_deadline = [0.0]


def crawl():
    """Discover pages via sitemap, falling back to following links.

    Returns (pages, errors, complete). complete=False means the page list may be
    partial (link crawl or time budget hit), so removals must not be reported.
    """
    _deadline[0] = time.time() + DOCS_TIME_BUDGET
    urls = sitemap_urls()
    pages, errors = {}, {}
    if urls:
        log(f"Docs: sitemap lists {len(urls)} pages")
        urls.add(DOCS_ROOT)
        with ThreadPoolExecutor(4) as ex:
            for u, res in zip(urls, ex.map(_safe_fetch, urls)):
                if isinstance(res, Exception):
                    errors[u] = res
                else:
                    pages[u] = res[0]
        timed_out = any(isinstance(e, TimeoutError) for e in errors.values())
        return pages, errors, not timed_out

    log("Docs: no sitemap, crawling links")
    queue, seen = [DOCS_ROOT], {DOCS_ROOT}
    while queue and len(pages) < MAX_DOC_PAGES and time.time() < _deadline[0]:
        batch, queue = queue[:4], queue[4:]
        with ThreadPoolExecutor(4) as ex:
            results = list(ex.map(_safe_fetch, batch))
        for u, res in zip(batch, results):
            if isinstance(res, Exception):
                errors[u] = res
                continue
            text, links = res
            pages[u] = text
            for l in links:
                full = clean_url(urllib.parse.urljoin(u + "/", l) if not l.startswith("http") else l)
                if full.endswith(".md"):
                    full = full[:-3]
                if in_scope(full) and full not in seen:
                    seen.add(full)
                    queue.append(full)
    return pages, errors, False


def _safe_fetch(u):
    if time.time() > _deadline[0]:
        return TimeoutError("docs time budget used up")
    try:
        return fetch_page(u)
    except Exception as e:
        return e


def page_title(text, url):
    for l in text.splitlines():
        if l.startswith("# "):
            return l[2:].strip()
    return url.rsplit("/", 1)[-1] or url


def doc_diff_summary(old, new):
    old_l, new_l = old.splitlines(), new.splitlines()
    sm = difflib.SequenceMatcher(None, old_l, new_l, autojunk=False)
    added, removed, sections = [], [], []

    def section_for(idx):
        for i in range(min(idx, len(new_l) - 1), -1, -1):
            if new_l[i].lstrip().startswith("#"):
                return new_l[i].lstrip("# ").strip()
        return None

    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            continue
        removed += [l for l in old_l[i1:i2] if l.strip()]
        added += [l for l in new_l[j1:j2] if l.strip()]
        s = section_for(j1)
        if s and s not in sections:
            sections.append(s)
    lines = [f"<code>+{len(added)} −{len(removed)}</code> lines"]
    if sections:
        lines.append("Sections: " + ", ".join(f"<i>{esc(short(s, 60))}</i>" for s in sections[:6]))
    if added:
        lines.append("")
        lines.append("<b>Added:</b>")
        lines += [f"➕ {esc(short(l, 200))}" for l in added[:8]]
        if len(added) > 8:
            lines.append(f"  …and {len(added) - 8} more")
    if removed:
        lines.append("")
        lines.append("<b>Removed:</b>")
        lines += [f"➖ {esc(short(l, 200))}" for l in removed[:8]]
        if len(removed) > 8:
            lines.append(f"  …and {len(removed) - 8} more")
    return lines, "\n".join(added + removed + sections)


def check_upstream(state, first_run):
    """Pull requests in upstream repos that mention GIWA: new ones, and merges."""
    msgs = []
    ustate = state.setdefault("upstream", {})
    for repo in UPSTREAM_REPOS:
        seen = ustate.setdefault(repo, {})
        repo_first = first_run or not seen.get("_init")
        try:
            prs = gh(f"/repos/{repo}/pulls", {"state": "all", "sort": "updated", "direction": "desc", "per_page": 50},
                     conditional=True)
        except HttpError as e:
            log(f"upstream {repo}: {e}")
            continue
        if prs is None:
            continue
        for pr in prs:
            text = " ".join([pr.get("title") or "", (pr.get("head") or {}).get("ref") or "", pr.get("body") or ""])
            if UPSTREAM_KEYWORD not in text.lower():
                continue
            key = str(pr["number"])
            status = "merged" if pr.get("merged_at") else pr.get("state")
            old = seen.get(key)
            seen[key] = status
            if repo_first or old == status:
                continue
            if old is None:
                emoji, what = "🔀", "New GIWA PR"
            elif status == "merged":
                emoji, what = "✅", "GIWA PR merged"
            elif status == "closed":
                emoji, what = "❌", "GIWA PR closed"
            else:
                emoji, what = "🔁", "GIWA PR reopened"
            body = short(pr.get("body") or "", 300)
            author = (pr.get("user") or {}).get("login", "")
            msgs.append("\n".join([
                header(emoji, f"{what} in {repo}", is_hot(pr.get("title"), pr.get("body"))),
                "",
                f"<b>#{pr['number']}: {esc(pr.get('title'))}</b>",
                f"by <i>{esc(author)}</i>",
                *([esc(body)] if body and old is None else []),
                "",
                link(pr["html_url"], "Open PR"),
            ]))
        seen["_init"] = True
    log(f"Upstream: {len(UPSTREAM_REPOS)} repos checked, {len(msgs)} alert(s)")
    return msgs


def check_docs(state, first_run):
    msgs = []
    dstate = state.setdefault("docs", {})
    known = dstate.setdefault("pages", {})
    pages, errors, from_sitemap = crawl()

    if not pages:
        dstate["fail_streak"] = dstate.get("fail_streak", 0) + 1
        log(f"Docs: fetch failed ({dstate['fail_streak']} in a row): {list(errors.values())[:1]}")
        if dstate["fail_streak"] == DOCS_FAIL_ALERT_AFTER and not first_run:
            msgs.append(header("⚠️", "Docs site unreachable", False) +
                        f"\n\n{link(DOCS_ROOT, DOCS_ROOT)} has failed {DOCS_FAIL_ALERT_AFTER} checks in a row.")
        return msgs
    if dstate.get("fail_streak", 0) >= DOCS_FAIL_ALERT_AFTER and not first_run:
        msgs.append(header("✅", "Docs site reachable again", False))
    dstate["fail_streak"] = 0

    os.makedirs(DOCS_SNAP_DIR, exist_ok=True)
    for url in sorted(pages):
        text = pages[url]
        h = hashlib.sha256(text.encode()).hexdigest()
        prev = known.get(url)
        title = page_title(text, url)
        if prev is None:
            if not first_run:
                hot = is_hot(text)
                preview = [l for l in text.splitlines() if l.strip() and not l.startswith("#")][:5]
                msgs.append("\n".join([
                    header("📄", f"New docs page: {title}", hot),
                    "",
                    *[esc(short(l, 200)) for l in preview],
                    "",
                    link(url, "Open page"),
                ]))
        elif prev["hash"] != h:
            try:
                with open(snap_path(url)) as f:
                    old_text = f.read()
            except FileNotFoundError:
                old_text = ""
            summary, changed = doc_diff_summary(old_text, text)
            msgs.append("\n".join([
                header("✏️", f"Docs updated: {title}", is_hot(changed)),
                "",
                *summary,
                "",
                link(url, "Open page"),
            ]))
        known[url] = {"hash": h, "title": title}
        with open(snap_path(url), "w") as f:
            f.write(text)

    # Removed pages: only trust a full sitemap listing, and never on a page that merely errored.
    if not from_sitemap:
        log("Docs: page list incomplete this run; not checking for removed pages")
    else:
        for url in list(known):
            if url not in pages and url not in errors:
                if not first_run:
                    msgs.append(header("🗑", f"Docs page removed: {known[url].get('title', url)}", False) +
                                f"\n\n<code>{esc(url)}</code>")
                del known[url]
                try:
                    os.remove(snap_path(url))
                except FileNotFoundError:
                    pass
    log(f"Docs: {len(pages)} pages fetched, {len(errors)} errors, {len(msgs)} alert(s)")
    return msgs


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
def main():
    if os.environ.get("GITHUB_ACTIONS") and not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        log("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID secrets are not set yet - skipping. See README.md.")
        return 1
    if "--test" in sys.argv:
        send_telegram("✅ <b>GIWA monitor test</b>\nTelegram is connected correctly.")
        return 0

    state = load_state()
    init = state.setdefault("initialized", {})
    fails = state.setdefault("fail_streaks", {})
    ETAGS.update(state.get("etags", {}))
    failures = []

    # GitHub and docs are handled one after the other, and each one's alerts are
    # sent and its state saved right away, so a slow docs site can never hold
    # back (or lose) GitHub alerts.
    for key, fn in (("github", check_github), ("upstream", check_upstream), ("docs", check_docs)):
        first = not init.get(key)
        backup = json.loads(json.dumps(state.get(key, {})))
        try:
            msgs = fn(state, first)
            if first and (state.get(key, {}).get("repos") or state.get(key, {}).get("pages") or key == "upstream"):
                init[key] = True
            if fails.get(key, 0) >= 3:
                msgs.append(f"✅ {key} check is working again")
            fails[key] = 0
            ETAGS.update(PENDING_ETAGS)
        except Exception as e:
            err = e
            log(f"{key} check failed: {e!r}")
            state[key] = backup  # discard partial progress so nothing is skipped
            failures.append(key)
            fails[key] = fails.get(key, 0) + 1
            msgs = []
        PENDING_ETAGS.clear()
        if key in failures and fails[key] == 3:
            msgs.append(f"⚠️ <b>GIWA monitor: {key} check failing</b>\n\n"
                        f"Failed 3 runs in a row. Last error:\n<code>{esc(short(repr(err), 300))}</code>")

        if key == "github" and not state.get("started_announced") and init.get("github"):
            n_pages = len(state.get("docs", {}).get("pages", {}))
            msgs.insert(0, "\n".join([
                "✅ <b>GIWA update monitor is live</b>",
                "",
                f"Watching {len(state['github']['repos'])} repos (all branches) in "
                f"{link('https://github.com/' + GITHUB_ORG, GITHUB_ORG)}",
                f"Watching {link(DOCS_ROOT, 'GIWA docs')}",
                "",
                "You'll get a message whenever something changes. "
                f"Alerts mentioning <i>{esc(', '.join(HOT_KEYWORDS))}</i> are marked 🔥.",
            ]))
            state["started_announced"] = True
            state["last_heartbeat"] = time.time()
        if key == "docs" and init.get("docs") and not state.get("docs_announced"):
            msgs.insert(0, f"📚 Docs baseline saved: watching {len(state['docs']['pages'])} pages on {link(DOCS_ROOT, 'GIWA docs')}")
            state["docs_announced"] = True

        # Send first; only persist state if sending worked, so nothing is lost.
        send_messages(msgs)
        state["last_run"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        state["etags"] = dict(ETAGS)
        save_state(state)

    now = time.time()
    if HEARTBEAT_DAYS and state.get("started_announced") and now - state.get("last_heartbeat", 0) > HEARTBEAT_DAYS * 86400:
        send_messages([f"🟢 GIWA monitor still running · "
                       f"{len(state.get('github', {}).get('repos', {}))} repos, "
                       f"{len(state.get('docs', {}).get('pages', {}))} docs pages watched"])
        state["last_heartbeat"] = now
        save_state(state)
    log(f"Done. Failed checks: {failures or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
