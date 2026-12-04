#!/usr/bin/env python3
"""Generate self-hosted neon telemetry SVGs from the GitHub GraphQL API.

Outputs (written to ../assets):
  telemetry.svg  - stat tiles (commits, opened PRs, issues, stars, repos, followers)
  languages.svg  - top languages by code size across public, non-fork repos
  activity.svg   - 52-week contribution heatmap
  recent.svg     - the most recently pushed public repositories

With --profile-root it also keeps the README mission board, the achievements,
assets/focus.svg and the banner tagline in sync (see profile_sync.py).

Env (used as defaults, overridable by flags):
  GH_TOKEN       - token for api.github.com (the Actions GITHUB_TOKEN is enough)
  PROFILE_LOGIN  - GitHub login (default: Sana-oss)
Run with --placeholder (or without a token) to write "sync pending" images.
"""
import argparse
import datetime
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from typing import NoReturn

import profile_sync

DEFAULT_OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets")

MAX_ATTEMPTS = 3
RETRY_BASE = 2  # seconds; doubled after each failed attempt
TIMEOUT = 30
RETRYABLE_STATUS = {429, 500, 502, 503, 504}

BG, PANEL, MUTED, TEXT = "#0a0e17", "#111a2a", "#8A9BB5", "#E6F1FF"
CYAN, MAGENTA, GREEN, AMBER = "#00F2FF", "#FF2BD6", "#00FF41", "#FFB000"
FONT = "'Courier New', ui-monospace, Menlo, Consolas, monospace"

# (label, color) for each telemetry tile, in render order.
TILES = (
    ("COMMITS / YR", CYAN),
    ("PRS OPENED / YR", MAGENTA),
    ("ISSUES / YR", GREEN),
    ("STARS", AMBER),
    ("PUBLIC REPOS", CYAN),
    ("FOLLOWERS", MAGENTA),
)

# SVG layout in user units.
SVG_W = 900
TILE_W, TILE_H = 130, 86
TILE_X0, TILE_STEP, TILE_Y = 30, 142, 52
TILE_VALUE_Y, TILE_LABEL_Y, TILE_STAMP_Y = 100, 124, 166
TELEMETRY_H = 180
HEAT_CELL, HEAT_GAP, HEAT_X0, HEAT_Y0 = 11, 3, 79, 56
LANG_X0, LANG_BAR_W, LANG_BAR_H, LANG_ROW_H, LANG_TOP = 210, 480, 18, 34, 56

QUERY = """
query($login:String!,$cursor:String){
  user(login:$login){
    followers{totalCount}
    repositories(ownerAffiliations:OWNER,isFork:false,privacy:PUBLIC,first:100,after:$cursor){
      totalCount
      pageInfo{hasNextPage endCursor}
      nodes{
        name
        description
        url
        pushedAt
        isArchived
        primaryLanguage{name}
        stargazerCount
        languages(first:10,orderBy:{field:SIZE,direction:DESC}){edges{size node{name}}}
      }
    }
    contributionsCollection{
      totalCommitContributions
      totalPullRequestContributions
      totalIssueContributions
      contributionCalendar{
        totalContributions
        weeks{contributionDays{weekday contributionCount}}
      }
    }
  }
}
"""


REPO_QUERY = """
query($owner:String!,$name:String!){
  repository(owner:$owner,name:$name){pushedAt isArchived}
}
"""


def die(message: str) -> NoReturn:
    """Exit with a readable message instead of a traceback."""
    raise SystemExit("gen_telemetry: " + str(message))


def backoff(attempt: int, reason: str, retry_after: str | None = None) -> None:
    delay = RETRY_BASE * (2 ** (attempt - 1))
    if retry_after and retry_after.isdigit():
        delay = max(delay, int(retry_after))
    delay = min(delay, 60)  # never stall an Actions job for an hour
    print("gen_telemetry: %s; retrying in %ds (attempt %d/%d)"
          % (reason, delay, attempt, MAX_ATTEMPTS), file=sys.stderr)
    time.sleep(delay)


def graphql(body: bytes, token: str, field: str = "user") -> dict:
    """POST one GraphQL request, retrying transient failures; returns data[field]."""
    headers = {
        "Authorization": "bearer " + token,
        "Content-Type": "application/json",
        "User-Agent": "profile-telemetry",
    }
    for attempt in range(1, MAX_ATTEMPTS + 1):
        retry_after = None
        req = urllib.request.Request("https://api.github.com/graphql", data=body, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                payload = json.load(r)
            if not isinstance(payload, dict):
                raise ValueError("expected a JSON object")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace").strip()[:300]
            exc.close()
            if exc.code not in RETRYABLE_STATUS:
                die("GitHub API returned HTTP %d%s"
                    % (exc.code, ": " + detail if detail else ""))
            reason = "GitHub API returned HTTP %d" % exc.code
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
        except OSError as exc:  # network/timeout failures (URLError is an OSError)
            reason = "could not reach GitHub API: %s" % exc
        except ValueError as exc:
            reason = "GitHub API returned invalid JSON: %s" % exc

        else:
            errors = payload.get("errors") or []
            if errors:
                messages = "; ".join(
                    e.get("message", str(e)) if isinstance(e, dict) else str(e)
                    for e in errors
                )
                if "rate limit" in messages.lower() and attempt < MAX_ATTEMPTS:
                    reason = "GitHub GraphQL rate limit: " + messages
                else:
                    die("GitHub GraphQL error: " + messages)
            else:
                try:
                    return payload["data"][field]
                except (KeyError, TypeError):
                    die("unexpected GitHub API response: missing data.%s" % field)

        if attempt == MAX_ATTEMPTS:
            die("%s (gave up after %d attempts)" % (reason, MAX_ATTEMPTS))
        backoff(attempt, reason, retry_after)


def fetch(login: str, token: str) -> dict:
    """Fetch the profile, following repository pagination to the last page."""
    cursor: str | None = None
    nodes: list[dict] = []
    user: dict | None = None
    while True:
        body = json.dumps(
            {"query": QUERY, "variables": {"login": login, "cursor": cursor}}
        ).encode()
        page_user = graphql(body, token)
        if user is None:
            user = page_user
        repos = page_user.get("repositories") or {}
        nodes.extend(repos.get("nodes") or [])
        info = repos.get("pageInfo") or {}
        cursor = info.get("endCursor") if info.get("hasNextPage") else None
        if not cursor:
            break

    assert user is not None
    if "repositories" in user:
        user["repositories"]["nodes"] = nodes
        total = user["repositories"].get("totalCount")
        if total is not None and len(nodes) != total:
            print("gen_telemetry: warning: fetched %d of %d repositories"
                  % (len(nodes), total), file=sys.stderr)
    return user


def private_lookup(token: str):
    """Build a lookup(repo) -> (pushedAt, isArchived) | None for private repos.

    Only these two facts are read; nothing else about the repo is ever shown.
    Any failure is a warning, never an error, so the profile still updates.
    """
    def lookup(repo: str):
        owner, _, name = repo.partition("/")
        body = json.dumps({"query": REPO_QUERY,
                           "variables": {"owner": owner, "name": name}}).encode()
        try:
            node = graphql(body, token, "repository")
        except SystemExit as exc:
            reason = str(exc).replace(repo, "<private repo>")
            print("gen_telemetry: warning: could not read private repo activity "
                  "(check PROFILE_PRIVATE_TOKEN and the repo name): %s" % reason, file=sys.stderr)
            return None
        if not isinstance(node, dict) or not node.get("pushedAt"):
            return None
        return node["pushedAt"], bool(node.get("isArchived"))
    return lookup


def esc(s: object) -> str:
    return html.escape(str(s), quote=True)


# Shared defs and motion for every generated panel. Animations run once on
# load, are staggered with d1..d6, and switch off for reduced-motion users.
DEFS = """  <defs>
    <linearGradient id="edge" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0" stop-color="%s"/><stop offset="1" stop-color="%s"/>
    </linearGradient>
    <pattern id="scan" width="4" height="4" patternUnits="userSpaceOnUse">
      <rect width="4" height="1" fill="#000" fill-opacity=".22"/>
    </pattern>
    <filter id="glow" x="-20%%" y="-60%%" width="140%%" height="220%%">
      <feGaussianBlur stdDeviation="3" result="b"/>
      <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>
    </filter>
  </defs>
  <style>
    .in { animation: in .7s cubic-bezier(.2,.8,.2,1) both; }
    .grow { transform-box: fill-box; transform-origin: left center; animation: grow 1.4s cubic-bezier(.2,.8,.2,1) both; }
    .pulse { animation: pulse 2s ease-in-out infinite; }
    .d1 { animation-delay: .1s; } .d2 { animation-delay: .2s; } .d3 { animation-delay: .3s; }
    .d4 { animation-delay: .4s; } .d5 { animation-delay: .5s; } .d6 { animation-delay: .6s; }
    @keyframes in { from { opacity: 0; transform: translateY(6px); } to { opacity: 1; transform: none; } }
    @keyframes grow { from { transform: scaleX(0); } to { transform: scaleX(1); } }
    @keyframes pulse { 0%%, 100%% { opacity: 1; } 50%% { opacity: .3; } }
    @media (prefers-reduced-motion: reduce) { .in, .grow, .pulse { animation: none; } }
  </style>
""" % (CYAN, MAGENTA)


def wrap(w: int, h: int, title: str, desc: str, body: str) -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" '
        'role="img" aria-labelledby="t d">\n'
        '  <title id="t">%s</title>\n  <desc id="d">%s</desc>\n%s'
        '  <rect width="%d" height="%d" rx="10" fill="%s"/>\n'
        '  <rect x=".5" y=".5" width="%d" height="%d" rx="10" fill="none" stroke="#1d2a3d"/>\n'
        '  <rect x="30" y="0" width="%d" height="2" fill="url(#edge)" filter="url(#glow)"/>\n'
        "%s"
        '  <rect width="%d" height="%d" rx="10" fill="url(#scan)"/>\n'
        "</svg>\n"
    ) % (w, h, w, h, esc(title), esc(desc), DEFS, w, h, BG, w - 1, h - 1, w - 60,
         body, w, h)


def header(text: str) -> str:
    """Section label with a live status dot, shared by every panel."""
    return ('    <circle class="pulse" cx="36" cy="29" r="4" fill="%s" filter="url(#glow)"/>\n'
            '    <text x="48" y="34" font-size="14" letter-spacing="3" fill="%s">%s</text>\n'
            % (GREEN, MUTED, esc(text)))


STAMP_RE = re.compile(r"SYNCED \d{4}-\d{2}-\d{2} UTC|SYNC PENDING[^<]*")


def strip_stamp(svg: str) -> str:
    """Normalize the sync line so a changed date alone is not a real diff."""
    return STAMP_RE.sub("<stamp>", svg)


def stamp(ok: bool) -> str:
    if ok:
        return datetime.datetime.now(datetime.timezone.utc).strftime("SYNCED %Y-%m-%d UTC")
    return "SYNC PENDING - FIRST RUN OF THE TELEMETRY ACTION UPDATES THIS"


def telemetry_svg(u: dict | None, login: str) -> str:
    if u:
        cc = u["contributionsCollection"]
        values = (
            cc["totalCommitContributions"],
            cc["totalPullRequestContributions"],
            cc["totalIssueContributions"],
            sum(n["stargazerCount"] for n in u["repositories"]["nodes"]),
            u["repositories"]["totalCount"],
            u["followers"]["totalCount"],
        )
    else:
        values = ("--",) * len(TILES)
    vals = [(v, label, color) for v, (label, color) in zip(values, TILES)]
    parts = ['  <g font-family="%s">\n' % FONT, header("// LIVE TELEMETRY")]
    for i, (v, label, color) in enumerate(vals):
        x = TILE_X0 + i * TILE_STEP
        cx = x + TILE_W // 2
        parts.append(
            '    <g class="in d%d">\n'
            '    <rect x="%d" y="%d" width="%d" height="%d" rx="6" fill="%s" stroke="%s" stroke-opacity=".25"/>\n'
            '    <rect x="%d" y="%d" width="%d" height="3" fill="%s" filter="url(#glow)"/>\n'
            '    <text x="%d" y="%d" font-size="30" font-weight="700" text-anchor="middle" fill="%s">%s</text>\n'
            '    <text x="%d" y="%d" font-size="11" letter-spacing="1" text-anchor="middle" fill="%s">%s</text>\n'
            '    </g>\n'
            % (i + 1, x, TILE_Y, TILE_W, TILE_H, PANEL, color, x, TILE_Y, TILE_W, color,
               cx, TILE_VALUE_Y, TEXT, esc(v), cx, TILE_LABEL_Y, MUTED, esc(label))
        )
    parts.append('    <text x="30" y="%d" font-size="11" letter-spacing="1" fill="%s">%s</text>\n'
                 % (TILE_STAMP_Y, MUTED, esc(stamp(bool(u)))))
    parts.append("  </g>\n")
    desc = "Stat tiles for %s: commits, opened pull requests and issues in the last year, stars, public repos, followers." % login
    return wrap(SVG_W, TELEMETRY_H, "Live telemetry", desc, "".join(parts))


def languages_svg(u: dict | None, login: str) -> str:
    palette = [CYAN, MAGENTA, GREEN, AMBER, MUTED]
    rows = []
    if u:
        totals = {}
        for repo in u["repositories"]["nodes"]:
            for e in repo["languages"]["edges"]:
                totals[e["node"]["name"]] = totals.get(e["node"]["name"], 0) + e["size"]
        all_bytes = sum(totals.values()) or 1
        top = sorted(totals.items(), key=lambda kv: -kv[1])[:5]
        rows = [(n, 100.0 * b / all_bytes) for n, b in top]
    h = LANG_TOP + max(len(rows), 1) * LANG_ROW_H + 28
    parts = ['  <g font-family="%s" font-size="14" letter-spacing="2">\n' % FONT, header("// TOP LANGUAGES")]
    if not rows:
        parts.append('    <text x="30" y="80" fill="%s">SYNC PENDING</text>\n' % MUTED)
    for i, (name, pct) in enumerate(rows):
        y = LANG_TOP + i * LANG_ROW_H
        c = palette[i % len(palette)]
        parts.append(
            '    <text x="30" y="%d" fill="%s">%s</text>\n'
            '    <rect x="%d" y="%d" width="%d" height="%d" fill="%s"/>\n'
            '    <rect class="grow d%d" x="%d" y="%d" width="%.1f" height="%d" fill="%s" filter="url(#glow)"/>\n'
            '    <text x="%d" y="%d" fill="%s">%.1f%%</text>\n'
            % (y + 14, TEXT, esc(name.upper()), LANG_X0, y, LANG_BAR_W, LANG_BAR_H, PANEL,
               i + 1, LANG_X0, y, LANG_BAR_W * pct / 100.0, LANG_BAR_H, c,
               LANG_X0 + LANG_BAR_W + 20, y + 14, c, pct)
        )
    parts.append('    <text x="30" y="%d" font-size="11" letter-spacing="1" fill="%s">%s</text>\n' % (h - 12, MUTED, esc(stamp(bool(u)))))
    parts.append("  </g>\n")
    desc = "Top programming languages by code size in public repositories of %s." % login
    return wrap(SVG_W, h, "Top languages", desc, "".join(parts))


def activity_svg(u: dict | None, login: str) -> str:
    cell, gap, x0, y0 = HEAT_CELL, HEAT_GAP, HEAT_X0, HEAT_Y0
    weeks = []
    total = None
    if u:
        cal = u["contributionsCollection"]["contributionCalendar"]
        # GraphQL returns partial first/last weeks, so place each day at its
        # real weekday index (0=Sun..6=Sat) instead of enumerating the days.
        weeks = []
        for w in cal["weeks"]:
            week = [0] * 7
            for d in w["contributionDays"]:
                week[d["weekday"]] = d["contributionCount"]
            weeks.append(week)
        total = cal["totalContributions"]
    mx = max([c for w in weeks for c in w] + [1])
    ramp = ["#0f1c2e", "#0e3a40", "#0a7f8a", "#00c6d4", CYAN]

    def level(c: int) -> int:
        if c <= 0:
            return 0
        return min(4, 1 + int(3.999 * c / mx))

    parts = ['  <g font-family="%s">\n' % FONT, header("// CONTRIBUTION ACTIVITY")]
    if not weeks:
        weeks = [[0] * 7 for _ in range(52)]
    for wi, w in enumerate(weeks):
        for di, c in enumerate(w):
            parts.append('    <rect x="%d" y="%d" width="%d" height="%d" rx="2" fill="%s"/>\n'
                         % (x0 + wi * (cell + gap), y0 + di * (cell + gap), cell, cell, ramp[level(c)]))
    label = "%d CONTRIBUTIONS IN THE LAST YEAR  |  %s" % (total, stamp(True)) if total is not None else stamp(False)
    parts.append('    <text x="30" y="%d" font-size="11" letter-spacing="1" fill="%s">%s</text>\n' % (y0 + 7 * (cell + gap) + 18, MUTED, esc(label)))
    parts.append("  </g>\n")
    desc = "Heatmap of daily contributions by %s over the last year." % login
    return wrap(SVG_W, y0 + 7 * (cell + gap) + 34, "Contribution activity", desc, "".join(parts))


RECENT_MAX = 4
RECENT_ROW_H, RECENT_TOP = 52, 52
DESC_MAX = 64
NAME_MAX = 40


def clip(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def recent_repos(u: dict | None, login: str) -> list[dict]:
    """Most recently pushed public repos, newest first, without this profile repo."""
    if not u:
        return []
    repos = [r for r in u["repositories"]["nodes"]
             if r.get("name") and r.get("pushedAt") and r["name"].lower() != login.lower()]
    repos.sort(key=lambda r: r["pushedAt"], reverse=True)
    return repos[:RECENT_MAX]


def recent_svg(u: dict | None, login: str) -> str:
    repos = recent_repos(u, login)
    h = RECENT_TOP + max(len(repos), 1) * RECENT_ROW_H + 26
    palette = [CYAN, MAGENTA, GREEN, AMBER]
    parts = ['  <g font-family="%s">\n' % FONT, header("// LATEST TRANSMISSIONS")]
    if not repos:
        parts.append('    <text x="30" y="80" font-size="14" letter-spacing="2" fill="%s">SYNC PENDING</text>\n' % MUTED)
    for i, r in enumerate(repos):
        y = RECENT_TOP + i * RECENT_ROW_H
        c = palette[i % len(palette)]
        lang = (r.get("primaryLanguage") or {}).get("name") or "N/A"
        meta = "%s  |  %s STARS  |  PUSHED %s" % (lang.upper(), r.get("stargazerCount", 0), r["pushedAt"][:10])
        parts.append(
            '    <g class="in d%d">\n'
            '    <rect x="30" y="%d" width="%d" height="%d" rx="6" fill="%s"/>\n'
            '    <rect x="30" y="%d" width="3" height="%d" fill="%s" filter="url(#glow)"/>\n'
            '    <text x="46" y="%d" font-size="15" font-weight="700" letter-spacing="1" fill="%s">&gt; %s</text>\n'
            '    <text x="%d" y="%d" font-size="11" letter-spacing="1" text-anchor="end" fill="%s">%s</text>\n'
            '    <text x="46" y="%d" font-size="12" fill="%s">%s</text>\n'
            '    </g>\n'
            % (i + 1, y, SVG_W - 60, RECENT_ROW_H - 8, PANEL, y, RECENT_ROW_H - 8, c,
               y + 18, c, esc(clip(r["name"], NAME_MAX)),
               SVG_W - 44, y + 18, MUTED, esc(meta),
               y + 35, TEXT, esc(clip(r.get("description") or "No description yet.", DESC_MAX)))
        )
    parts.append('    <text x="30" y="%d" font-size="11" letter-spacing="1" fill="%s">%s</text>\n'
                 % (h - 12, MUTED, esc(stamp(bool(u)))))
    parts.append("  </g>\n")
    desc = "The most recently updated public repositories of %s." % login
    return wrap(SVG_W, h, "Latest transmissions", desc, "".join(parts))


OUTPUTS = (
    ("telemetry.svg", telemetry_svg),
    ("languages.svg", languages_svg),
    ("activity.svg", activity_svg),
    ("recent.svg", recent_svg),
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate GitHub telemetry SVGs for a profile README."
    )
    parser.add_argument(
        "--login", default=os.environ.get("PROFILE_LOGIN", "Sana-oss"),
        help="GitHub login to report on (env: PROFILE_LOGIN)",
    )
    parser.add_argument(
        "--token", default=os.environ.get("GH_TOKEN"),
        help="GitHub API token (env: GH_TOKEN); without one, placeholders are written",
    )
    parser.add_argument(
        "--out", default=DEFAULT_OUT,
        help="output directory for the SVGs (default: repository assets/)",
    )
    parser.add_argument(
        "--profile-root", default=None,
        help="repository root holding README.md, profile.json and assets/; "
             "when given, the generated profile sections are kept in sync",
    )
    parser.add_argument(
        "--private-token", default=os.environ.get("PROFILE_PRIVATE_TOKEN"),
        help="optional read-only token used only to see when private projects "
             "last had activity (env: PROFILE_PRIVATE_TOKEN)",
    )
    parser.add_argument(
        "--placeholder", action="store_true",
        help="write 'sync pending' SVGs without calling the API",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    placeholder = args.placeholder or not args.token
    u = None if placeholder else fetch(args.login, args.token)
    try:
        os.makedirs(args.out, exist_ok=True)
    except OSError as exc:
        die("could not create output directory %s: %s" % (args.out, exc))
    written = 0
    for name, fn in OUTPUTS:
        path = os.path.join(args.out, name)
        rendered = fn(u, args.login)
        try:
            with open(path, encoding="utf-8") as f:
                existing = f.read()
        except FileNotFoundError:
            existing = None
        except (OSError, UnicodeError) as exc:
            die("could not read %s: %s" % (name, exc))
        if existing is not None and strip_stamp(existing) == strip_stamp(rendered):
            continue  # only the sync date changed - avoid a needless commit
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(rendered)
        except OSError as exc:
            die("could not write %s: %s" % (name, exc))
        written += 1
    mode = "placeholder" if placeholder else "live data"
    print("wrote %d of %d SVGs (%s, %d unchanged)"
          % (written, len(OUTPUTS), mode, len(OUTPUTS) - written))
    if args.profile_root and u is not None:
        lookup = private_lookup(args.private_token) if args.private_token else None
        try:
            changed = profile_sync.sync(u, args.login, args.profile_root, lookup_private=lookup)
        except profile_sync.ConfigError as exc:
            # The SVGs above are already written; leave README/focus/banner as they
            # were and fail the run so the typo is noticed.
            message = str(exc).replace("%", "%25").replace("\r", "").replace("\n", "%0A")
            print("::error file=profile.json,title=Profile sync skipped::%s" % message)
            print("gen_telemetry: profile sync skipped: %s" % exc, file=sys.stderr)
            return 1
        print("profile sync: %s" % (", ".join(changed) if changed else "no changes"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
