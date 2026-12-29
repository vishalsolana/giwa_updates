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
# Ethereum L1: watch for OP Stack chains deployed with these chain IDs.
L1_RPC = os.environ.get("L1_RPC", "https://ethereum-rpc.publicnode.com")
L1_CHAIN_IDS = [int(c) for c in os.environ.get("L1_CHAIN_IDS", "9134").split(",") if c.strip()]
# Deployments already known when this feature was added (chain 9134, 12 Dec 2026).
L1_SEED_TXS = [t.strip() for t in os.environ.get(
    "L1_SEED_TXS", "0x13f0a41f51bc27a1ae1e0e0e8cc7edb9d6c97c217eadfc8c318b3642ed536ffc").split(",") if t.strip()]
L1_MAX_BLOCKS = int(os.environ.get("L1_MAX_BLOCKS", "400"))  # ~80 min of blocks per run at most
L1_CURSOR_FILE = os.environ.get("L1_CURSOR_FILE", os.path.join(os.path.dirname(os.path.abspath(__file__)), ".l1cache", "cursor.json"))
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


def fmt_time(iso=None):
    """'2026-12-10T09:12:00Z' -> '10 Dec 2026, 09:12 UTC' (now if missing)."""
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00")) if iso else datetime.now(timezone.utc)
    except (ValueError, AttributeError):
        dt = datetime.now(timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%-d %b %Y, %H:%M UTC")


def card(source, title, subject_url, summary=(), when=None, source_url=None, hot=False, kind="NEW UPDATE"):
    """One alert in the channel's standard layout:

    🔵 NEW UPDATE · GitHub

    New commits in giwa-io/node
    github.com/giwa-io/node

    (short summary)

    🕒 10 Dec 2026, 09:12 UTC
    🔗 View source
    """
    badge = "🔥 <b>MAINNET SIGNAL</b>" if hot else f"🔵 <b>{esc(kind)}</b>"
    label = re.sub(r"^https?://", "", subject_url or "").rstrip("/")
    lines = [f"{badge} · {esc(source)}", "", f"<b>{esc(title)}</b>"]
    if subject_url:
        lines.append(f'<i>{link(subject_url, label)}</i>')
    summary = [l for l in summary]
    while summary and not summary[-1].strip():
        summary.pop()
    if summary:
        lines += [""] + summary
    lines += ["", f"🕒 {fmt_time(when)}"]
    if source_url:
        lines.append(f"🔗 {link(source_url, 'View source')}")
    return "\n".join(lines)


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
        return [f"History rewritten / force-pushed (now at <code>{new[:7]}</code>)"], "", None, None
    commits = c.get("commits", [])
    files = c.get("files", []) or []
    total = c.get("total_commits", len(commits))
    adds = sum(f.get("additions", 0) for f in files)
    dels = sum(f.get("deletions", 0) for f in files)
    for cm in commits[-5:][::-1]:
        msg = cm["commit"]["message"]
        author = (cm.get("author") or {}).get("login") or cm["commit"]["author"]["name"]
        lines.append(f"• {esc(short(msg.splitlines()[0], 100))} — <i>{esc(author)}</i>")
    if total > 5:
        lines.append(f"• …and {total - 5} more commit(s)")
    hot_text += [cm["commit"]["message"] for cm in commits]
    for f in files:
        hot_text.append(f["filename"])
        hot_text.append(f.get("patch", "") or "")
    if files:
        names = ", ".join(f"<code>{esc(f['filename'].rsplit('/', 1)[-1])}</code>" for f in files[:3])
        more = f" +{len(files) - 3} more" if len(files) > 3 else ""
        lines.append(f"📁 {len(files)} file(s) · <code>+{adds} −{dels}</code> · {names}{more}")
    when = commits[-1]["commit"]["committer"]["date"] if commits else None
    return lines, "\n".join(hot_text), c.get("html_url"), when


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
                msgs.append(card(
                    "GitHub", f"New repo {name}", r["html_url"],
                    [esc(short(r.get("description") or "(no description)", 200))],
                    r.get("created_at"), r["html_url"], hot))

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
            notes = [l.strip() for l in body.splitlines() if l.strip() and not l.lstrip().startswith(("<!--", "**Full Changelog"))]
            notes = [re.sub(r"^[*-]\s+", "• ", re.sub(r"^#+\s*", "", l)).replace("**", "") for l in notes]
            summary = [esc(short(l, 140)) for l in notes[:6]]
            if len(notes) > 6:
                summary.append("…")
            if rel.get("name") and rel.get("name") != rel.get("tag_name"):
                summary.insert(0, f"<i>{esc(rel['name'])}</i>")
            msgs.append(card(
                "GitHub", f"{kind} {rel.get('tag_name')}", r["html_url"], summary,
                rel.get("published_at") or rel.get("created_at"), rel["html_url"], hot))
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
                        summary, hot_text, cmp_url, when = summarize_compare(org, name, base, sha)
                    else:
                        summary, hot_text, cmp_url, when = [], "", None, None
                    msgs.append(card(
                        "GitHub", f"New branch {br}", r["html_url"], summary,
                        when, cmp_url or url_branch, is_hot(br, hot_text)))
                else:
                    summary, hot_text, cmp_url, when = summarize_compare(org, name, old_sha, sha)
                    title = f"New commits in {org}/{name}" + ("" if br == default else f" ({br})")
                    msgs.append(card(
                        "GitHub", title, r["html_url"], summary,
                        when, cmp_url or url_branch, is_hot(br, hot_text)))
            for br in old_br:
                if br not in branches and not first_run:
                    msgs.append(card("GitHub", f"Branch deleted {br}", r["html_url"], hot=is_hot(br)))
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
                    msgs.append(card(
                        "GitHub", f"New tag {t}", r["html_url"],
                        source_url=f"{r['html_url']}/releases/tag/{urllib.parse.quote(t)}", hot=is_hot(t)))
        rs["tags"] = tags

    for name in list(old_repos):
        if name not in seen:
            if not first_run:
                msgs.append(card("GitHub", f"Repo removed or made private: {name}",
                                 f"https://github.com/{org}/{name}", kind="ALERT"))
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
        if (status == 200 and "html" not in ctype.lower() and not text.lstrip().lower().startswith(("<!doctype", "<html"))
                and "# Page Not Found" not in text[:2000]):
            links = re.findall(r"\]\((https?://[^)\s]+|/[^)\s]*)\)", text)
            return normalize(text), links
    except HttpError as e:
        if e.status not in (404, 410):
            raise  # temporary problem: skip the page this run instead of reading the HTML version
    # Only pages without a markdown version are read as HTML.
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
    lines = []
    if sections:
        lines.append("Sections: " + ", ".join(f"<i>{esc(short(x, 50))}</i>" for x in sections[:4]))
    lines += [f"➕ {esc(short(l, 140))}" for l in added[:4]]
    if len(added) > 4:
        lines.append(f"➕ …and {len(added) - 4} more line(s)")
    lines += [f"➖ {esc(short(l, 140))}" for l in removed[:4]]
    if len(removed) > 4:
        lines.append(f"➖ …and {len(removed) - 4} more line(s)")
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
                prefix, when = "PR", pr.get("created_at")
            elif status == "merged":
                prefix, when = "PR merged", pr.get("merged_at")
            elif status == "closed":
                prefix, when = "PR closed", pr.get("closed_at")
            else:
                prefix, when = "PR reopened", pr.get("updated_at")
            author = (pr.get("user") or {}).get("login", "")
            summary = [f"#{pr['number']} by <i>{esc(author)}</i>"]
            body = short(pr.get("body") or "", 200)
            if body and old is None:
                summary.append(esc(body))
            source = {"ethereum-optimism/superchain-registry": "Superchain Registry",
                      "ethereum-optimism/superchain-ops": "Superchain Ops",
                      "ethereum-optimism/optimism": "Optimism",
                      "ethereum-lists/chains": "Chain List"}.get(repo, repo)
            msgs.append(card(
                source, f"{prefix}: {pr.get('title')}", f"https://github.com/{repo}", summary,
                when, pr["html_url"], is_hot(pr.get("title"), pr.get("body"))))
        seen["_init"] = True
    log(f"Upstream: {len(UPSTREAM_REPOS)} repos checked, {len(msgs)} alert(s)")
    return msgs


# --------------------------------------------------------------------------
# Ethereum L1 (on-chain) monitoring
# --------------------------------------------------------------------------
# Verified against the real chain-9134 deployment (tx 0x13f0a41f…, block 26617481):
TOPIC_PROXY_CREATION = "0x2b0807147ac5f5ad7b63c6e9cb89ca7845eb37da447c7f6ecf18ae41fcab8815"  # ProxyCreation(string,address)
TOPIC_DEPOSIT = "0xb3813568d9991fc951961fcb4c784893574240a28925604d09fc577c55bb7c32"  # TransactionDeposited(address,address,uint256,bytes)
SEL_SYSTEM_CONFIG = "0x33d7e2bd"  # OptimismPortal.systemConfig()
SEL_L2_CHAIN_ID = "0xd6ae3cd5"    # SystemConfig.l2ChainId()
SEL_BATCHER_HASH = "0xe81b2c6d"   # SystemConfig.batcherHash()
SEL_OWNER = "0x8da5cb5b"          # owner()
ETHERSCAN = "https://etherscan.io"
DEPOSIT_MILESTONES = [10, 100, 1000, 10000, 100000]
ETH_MILESTONES = [1, 10, 100, 1000, 10000, 100000]


def rpc(method, params):
    data = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    for attempt in range(3):
        try:
            req = urllib.request.Request(L1_RPC, data=data, headers={"Content-Type": "application/json", "User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                res = json.loads(r.read())
            if "error" in res:
                raise RuntimeError(f"RPC {method}: {res['error']}")
            return res["result"]
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code != 429:
                raise RuntimeError(f"RPC {method}: HTTP {e.code}")
            if attempt == 2:
                raise
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))


def eth_call_addr(to, sel, block="latest"):
    try:
        out = rpc("eth_call", [{"to": to, "data": sel}, block])
        return "0x" + out[-40:] if out and len(out) >= 66 else None
    except RuntimeError:
        return None


def eth_call_uint(to, sel, block="latest"):
    try:
        out = rpc("eth_call", [{"to": to, "data": sel}, block])
        return int(out, 16) if out and out != "0x" else None
    except RuntimeError:
        return None


def short_addr(a):
    return f"{a[:6]}…{a[-4:]}" if a else "?"


def addr_link(a):
    return link(f"{ETHERSCAN}/address/{a}", short_addr(a))


def block_time(bn):
    b = rpc("eth_getBlockByNumber", [hex(bn), False])
    return datetime.fromtimestamp(int(b["timestamp"], 16), timezone.utc).isoformat()


def nonce_at(addr, bn):
    """Nonce at block bn. Public nodes keep only recent state, so for older blocks
    fall back to: 'latest' if the deploy is only minutes old, else 0 (fresh wallet)."""
    try:
        return int(rpc("eth_getTransactionCount", [addr, hex(bn)]), 16)
    except RuntimeError:
        head = int(rpc("eth_blockNumber", []), 16)
        return int(rpc("eth_getTransactionCount", [addr, "latest"]), 16) if head - bn < 20 else 0


def inspect_deploy_tx(txh, chain_ids):
    """If txh deployed an OP Stack chain with one of chain_ids, return its details."""
    tx = rpc("eth_getTransactionByHash", [txh])
    rcpt = rpc("eth_getTransactionReceipt", [txh])
    if not tx or not rcpt or rcpt.get("status") != "0x1":
        return None
    contracts = {}
    for lg in rcpt["logs"]:
        if lg["topics"] and lg["topics"][0] == TOPIC_PROXY_CREATION:
            d = lg["data"][2:]
            try:
                addr = "0x" + d[88:128]
                ln = int(d[128:192], 16)
                name = bytes.fromhex(d[192:192 + ln * 2]).decode(errors="replace")
                contracts[name] = addr
            except ValueError:
                continue
    portal = contracts.get("OptimismPortal")
    if not portal:
        return None
    bn = int(rcpt["blockNumber"], 16)
    sc = eth_call_addr(portal, SEL_SYSTEM_CONFIG)
    cid = eth_call_uint(sc, SEL_L2_CHAIN_ID) if sc else None
    if cid is None:  # older contracts: fall back to the chain id found in the calldata
        words = {tx["input"][10 + i:74 + i] for i in range(0, len(tx["input"]) - 10, 64)}
        cid = next((c for c in chain_ids if f"{c:064x}" in words), None)
    if cid not in chain_ids:
        return None
    batcher = eth_call_addr(sc, SEL_BATCHER_HASH) if sc else None
    return {
        "chain_id": cid, "tx": txh, "block": bn, "deployer": tx["from"], "opcm": tx.get("to"),
        "system_config": sc, "portal": portal, "owner": eth_call_addr(sc, SEL_OWNER) if sc else None,
        "batcher": batcher, "contracts": contracts,
        "batcher_nonce_at_deploy": nonce_at(batcher, bn) if batcher else 0,
        "deposits": 0, "deposit_eth": 0.0, "eth_deposits": 0,
    }


def deploy_card(dep, hot=True):
    when = block_time(dep["block"])
    lines = [
        f"SystemConfig {addr_link(dep['system_config'])} · Portal {addr_link(dep['portal'])}",
        f"Deployer {addr_link(dep['deployer'])} · Owner {addr_link(dep['owner'])}",
        f"Batcher {addr_link(dep['batcher'])}",
        "",
        "⚠️ Not confirmed by GIWA yet. Could be a copycat. Don't bridge funds until GIWA announces it.",
    ]
    return card("Ethereum L1", f"OP Stack chain with chain ID {dep['chain_id']} deployed on Ethereum",
                f"{ETHERSCAN}/address/{dep['system_config']}", lines, when,
                f"{ETHERSCAN}/tx/{dep['tx']}", hot)


def scan_blocks(frm, to, chain_ids):
    """Look through every transaction in blocks frm..to for a chain deployment."""
    words = {f"{c:064x}": c for c in chain_ids}
    found = []

    def one(bn):
        b = rpc("eth_getBlockByNumber", [hex(bn), True])
        hits = []
        for tx in (b or {}).get("transactions", []):
            inp = tx.get("input") or ""
            if len(inp) < 10 + 64 * 10 or not tx.get("to"):
                continue
            if any(inp[10 + i:74 + i] in words for i in range(0, len(inp) - 10, 64)):
                hits.append(tx["hash"])
        return hits

    with ThreadPoolExecutor(4) as ex:
        for hits in ex.map(one, range(frm, to + 1)):
            for h in hits:
                d = inspect_deploy_tx(h, chain_ids)
                if d:
                    found.append(d)
    return found


def count_deposits(portal, frm, to):
    """Return (count, total ETH minted, count with ETH, first ETH deposit (block, eth, tx, from))."""
    n, eth, n_eth, first = 0, 0.0, 0, None
    step = 10000
    for start in range(frm, to + 1, step):
        logs = rpc("eth_getLogs", [{"address": portal, "fromBlock": hex(start),
                                    "toBlock": hex(min(start + step - 1, to)), "topics": [TOPIC_DEPOSIT]}])
        for lg in logs:
            n += 1
            d = lg["data"][2:]
            try:
                mint = int(d[128:192], 16) / 1e18  # opaqueData starts with uint256 mint
            except ValueError:
                mint = 0
            if mint > 0:
                eth += mint
                n_eth += 1
                if first is None:
                    first = (int(lg["blockNumber"], 16), mint, lg["transactionHash"], "0x" + lg["topics"][1][-40:])
    return n, eth, n_eth, first


def load_cursor():
    try:
        with open(L1_CURSOR_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def save_cursor(c):
    os.makedirs(os.path.dirname(L1_CURSOR_FILE), exist_ok=True)
    with open(L1_CURSOR_FILE, "w") as f:
        json.dump(c, f)


PENDING_CURSOR = {}


def check_l1(state, first_run):
    if not L1_RPC or not L1_CHAIN_IDS:
        return []
    msgs = []
    lstate = state.setdefault("l1", {})
    deps = lstate.setdefault("deployments", {})
    cursor = load_cursor()  # kept in the Actions cache, not in git (it changes every run)
    head = int(rpc("eth_blockNumber", []), 16)

    # 1) Known deployments (seeds) - picked up once, without a "new deploy" alert.
    for txh in L1_SEED_TXS:
        if any(d["tx"].lower() == txh.lower() for d in deps.values()):
            continue
        d = inspect_deploy_tx(txh, L1_CHAIN_IDS)
        if d:
            d["seeded"] = True
            deps[d["system_config"]] = d

    # 2) New deployments: scan new blocks.
    start = cursor.get("block", head - 25) + 1
    if head - start + 1 > L1_MAX_BLOCKS:
        log(f"L1: {head - start + 1} blocks behind, scanning only the last {L1_MAX_BLOCKS}")
        start = head - L1_MAX_BLOCKS + 1
    if start <= head:
        for d in scan_blocks(start, head, L1_CHAIN_IDS):
            if d["system_config"] in deps:
                continue
            deps[d["system_config"]] = d
            if not first_run:
                msgs.append(deploy_card(d))
    cursor["block"] = head

    # 3) Activity on each tracked deployment.
    pcur = cursor.setdefault("portal", {})
    for sc, d in deps.items():
        new_seed = d.pop("seeded", False)
        # bridge deposits
        if d["portal"] in pcur:
            n, eth, n_eth, first = count_deposits(d["portal"], pcur[d["portal"]] + 1, head)
            n, eth, n_eth = d["deposits"] + n, d["deposit_eth"] + eth, d["eth_deposits"] + n_eth
        else:  # cursor lost or new deployment: recount everything
            n, eth, n_eth, first = count_deposits(d["portal"], d["block"], head)
            if d.get("eth_deposits"):
                first = None  # already reported earlier
        pcur[d["portal"]] = head
        old_n, old_eth = d["deposits"], d["deposit_eth"]
        d["deposits"], d["deposit_eth"], d["eth_deposits"] = n, round(eth, 6), n_eth
        # batcher
        batcher = eth_call_addr(sc, SEL_BATCHER_HASH) or d["batcher"]
        nonce = int(rpc("eth_getTransactionCount", [batcher, "latest"]), 16)
        old_batcher, d["batcher"] = d["batcher"], batcher
        was_active = d.get("batcher_active", False)
        d["batcher_active"] = nonce > d.get("batcher_nonce_at_deploy", 0) if batcher == old_batcher else was_active
        d["batcher_txs"] = nonce - d.get("batcher_nonce_at_deploy", 0)

        cid = d["chain_id"]
        subject = f"{ETHERSCAN}/address/{d['portal']}"
        if first_run or new_seed:
            msgs.append(card(
                "Ethereum L1", f"Now tracking chain {cid} on Ethereum", f"{ETHERSCAN}/address/{sc}", [
                    f"Deployed {fmt_time(block_time(d['block']))} by {addr_link(d['deployer'])}",
                    f"Batcher {addr_link(batcher)}: {'active, ' + str(d['batcher_txs']) + ' txs' if d['batcher_active'] else 'not active yet'}",
                    f"Bridge (OptimismPortal): {n} deposit(s), {eth:.4f} ETH bridged in",
                    "",
                    "⚠️ Not confirmed by GIWA yet. Don't bridge funds until GIWA announces it.",
                ], None, f"{ETHERSCAN}/tx/{d['tx']}", True))
            continue
        if batcher != old_batcher:
            msgs.append(card("Ethereum L1", f"Chain {cid}: batcher changed to {short_addr(batcher)}",
                             f"{ETHERSCAN}/address/{sc}", [f"Old batcher {addr_link(old_batcher)}"],
                             None, f"{ETHERSCAN}/address/{batcher}", True))
        if d["batcher_active"] and not was_active:
            msgs.append(card("Ethereum L1", f"Chain {cid}: batcher {short_addr(batcher)} is sending transactions on Ethereum",
                             f"{ETHERSCAN}/address/{batcher}",
                             ["The chain is producing blocks. Still not proof that it is GIWA's."],
                             None, f"{ETHERSCAN}/address/{batcher}", True))
        if first and not old_eth:
            fb, feth, ftx, ffrom = first
            msgs.append(card("Ethereum L1", f"Chain {cid}: first ETH bridged in ({feth:g} ETH)", subject,
                             [f"From {addr_link(ffrom)}",
                              "People are bridging to a chain GIWA has not confirmed. Do not send funds there."],
                             block_time(fb), f"{ETHERSCAN}/tx/{ftx}", True))
        for m in DEPOSIT_MILESTONES:
            if old_n < m <= n:
                msgs.append(card("Ethereum L1", f"Chain {cid}: {m:,} bridge deposits", subject,
                                 [f"Total bridged in: {eth:,.4f} ETH"], None, subject, True))
        for m in ETH_MILESTONES:
            if old_eth < m <= eth:
                msgs.append(card("Ethereum L1", f"Chain {cid}: over {m:,} ETH bridged in", subject,
                                 [f"{n:,} deposits so far"], None, subject, True))
    PENDING_CURSOR.clear()
    PENDING_CURSOR.update(cursor)  # saved by main() only after the alerts are sent
    log(f"L1: head {head}, {len(deps)} deployment(s) tracked, {len(msgs)} alert(s)")
    return msgs


def is_md(text):
    return text.lstrip().startswith("> For the complete documentation index") or text.lstrip().startswith("# ")


def check_docs(state, first_run):
    msgs = []
    dstate = state.setdefault("docs", {})
    known = dstate.setdefault("pages", {})
    pages, errors, from_sitemap = crawl()

    if not pages:
        dstate["fail_streak"] = dstate.get("fail_streak", 0) + 1
        log(f"Docs: fetch failed ({dstate['fail_streak']} in a row): {list(errors.values())[:1]}")
        if dstate["fail_streak"] == DOCS_FAIL_ALERT_AFTER and not first_run:
            msgs.append(card("Docs", "Docs site unreachable", DOCS_ROOT,
                             [f"Failed {DOCS_FAIL_ALERT_AFTER} checks in a row."], kind="ALERT"))
        return msgs
    if dstate.get("fail_streak", 0) >= DOCS_FAIL_ALERT_AFTER and not first_run:
        msgs.append(card("Docs", "Docs site reachable again", DOCS_ROOT, kind="OK"))
    dstate["fail_streak"] = 0

    os.makedirs(DOCS_SNAP_DIR, exist_ok=True)
    for url in sorted(pages):
        text = pages[url]
        h = hashlib.sha256(text.encode()).hexdigest()
        prev = known.get(url)
        if prev is not None and prev["hash"] != h:
            try:
                with open(snap_path(url)) as f:
                    old_md = is_md(f.read())
            except FileNotFoundError:
                old_md = is_md(text)
            if old_md != is_md(text):
                # Same page read in the other format (markdown vs HTML): not a real change.
                log(f"Docs: {url} came back as {'markdown' if is_md(text) else 'HTML'}; ignoring this run")
                continue
        title = page_title(text, url)
        if prev is None:
            if not first_run:
                hot = is_hot(text)
                preview = [l for l in text.splitlines() if l.strip() and not l.startswith("#")][:5]
                msgs.append(card("Docs", f"New page: {title}", url,
                                 [esc(short(l, 160)) for l in preview[:3]], None, url, hot))
        elif prev["hash"] != h:
            try:
                with open(snap_path(url)) as f:
                    old_text = f.read()
            except FileNotFoundError:
                old_text = ""
            summary, changed = doc_diff_summary(old_text, text)
            msgs.append(card("Docs", f"Page updated: {title}", url, summary, None, url, is_hot(changed)))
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
                    msgs.append(card("Docs", f"Page removed: {known[url].get('title', url)}", url))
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
    for key, fn in (("github", check_github), ("upstream", check_upstream), ("l1", check_l1), ("docs", check_docs)):
        first = not init.get(key)
        backup = json.loads(json.dumps(state.get(key, {})))
        try:
            msgs = fn(state, first)
            if first and (state.get(key, {}).get("repos") or state.get(key, {}).get("pages") or key in ("upstream", "l1")):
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
        if key == "l1" and key not in failures and PENDING_CURSOR:
            save_cursor(PENDING_CURSOR)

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
