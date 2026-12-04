#!/usr/bin/env python3
"""Keep the generated parts of the profile in sync with GitHub.

From the repository list gen_telemetry already fetched, this rewrites:
  README.md          the MISSIONS and ACHIEVEMENTS blocks (between marker comments)
  assets/focus.svg   the "current focus" terminal panel
  assets/banner.svg  the active-missions tagline

profile.json holds only what GitHub cannot know: manual projects (private repos,
work done elsewhere), what is being learned, and per-repo tweaks. This module never touches the
network; the optional private-repo activity lookup is injected by the caller.
"""
import dataclasses
import datetime
import html
import json
import os
import re
import sys
from typing import Callable

PANEL, MUTED, TEXT = "#111a2a", "#8A9BB5", "#E6F1FF"
CYAN, MAGENTA, GREEN, AMBER = "#00F2FF", "#FF2BD6", "#00FF41", "#FFB000"

STATUSES = ("auto", "active", "complete")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
URL_RE = re.compile(r"^https?://[^\s<>\"]+$")
SMALL_WORDS = {"a", "an", "and", "for", "in", "of", "on", "the", "to"}
FOCUS_BAR_X, FOCUS_BAR_W = 620, 250
FOCUS_TEXT_LIMIT = 612  # text must end before the status bar starts (x=620)


class ConfigError(Exception):
    """profile.json is unreadable or holds a value the sync cannot use."""


def warn(message: str) -> None:
    print("gen_telemetry: warning: " + message, file=sys.stderr)


# --------------------------------------------------------------------------- #
# profile.json
# --------------------------------------------------------------------------- #

def _path(where: str, key: str) -> str:
    return where + "." + key if where else key


def _check_keys(entry: dict, allowed: set, where: str) -> None:
    for key in entry:
        if key not in allowed and not key.startswith("_"):
            warn("profile.json: unknown key %r in %s ignored" % (key, where or "the top level"))


def _text(entry: dict, key: str, where: str, required: bool = False) -> str:
    value = entry.get(key)
    if value is None:
        if required:
            raise ConfigError("%s is required" % _path(where, key))
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        raise ConfigError("%s must be %s" % (_path(where, key), "non-empty text" if required else "text"))
    return " ".join(value.split())


def _int(entry: dict, key: str, default: int, lo: int, hi: int, where: str) -> int:
    value = entry.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise ConfigError("%s must be a whole number from %d to %d" % (_path(where, key), lo, hi))
    return value


def _list(entry: dict, key: str) -> list:
    value = entry.get(key, [])
    if not isinstance(value, list):
        raise ConfigError("%s must be a list" % key)
    return value


def _mission_entry(entry: object, where: str, manual: bool) -> dict:
    if not isinstance(entry, dict):
        raise ConfigError("%s must be an object" % where)
    allowed = {"title", "short", "blurb", "fallback", "difficulty", "status"}
    if manual:
        allowed |= {"tag", "repo", "url"}
    _check_keys(entry, allowed, where)
    out = {
        "title": _text(entry, "title", where, required=manual),
        "short": _text(entry, "short", where),
        "blurb": _text(entry, "blurb", where),
        "fallback": _text(entry, "fallback", where),
        "tag": _text(entry, "tag", where),
        "repo": _text(entry, "repo", where),
        "url": _text(entry, "url", where),
        "difficulty": _int(entry, "difficulty", 0, 1, 5, where) if "difficulty" in entry else 0,
        "status": entry.get("status", "auto"),
    }
    if out["status"] not in STATUSES:
        raise ConfigError("%s must be one of: %s" % (_path(where, "status"), ", ".join(STATUSES)))
    if out["repo"] and not REPO_RE.match(out["repo"]):
        raise ConfigError('%s must look like "owner/name"' % _path(where, "repo"))
    if out["url"] and not URL_RE.match(out["url"]):
        raise ConfigError("%s must be a web address starting with https://" % _path(where, "url"))
    return out


EMPTY_ENTRY = _mission_entry({}, "", manual=False)


def normalize_config(raw: object) -> dict:
    """Validate profile.json and fill in defaults. Raises ConfigError."""
    if not isinstance(raw, dict):
        raise ConfigError("the file must contain a JSON object")
    _check_keys(raw, {"active_days", "max_missions", "focus_max", "exclude",
                      "repos", "manual", "learning", "achievements"}, "")
    cfg = {
        "active_days": _int(raw, "active_days", 45, 1, 365, ""),
        "max_missions": _int(raw, "max_missions", 8, 1, 20, ""),
        "focus_max": _int(raw, "focus_max", 3, 1, 6, ""),
        "exclude": [],
        "repos": {},
        "manual": [],
        "learning": [],
        "achievements": [],
    }
    for name in _list(raw, "exclude"):
        if not isinstance(name, str):
            raise ConfigError("exclude must be a list of repository names")
        cfg["exclude"].append(name)
    repos = raw.get("repos", {})
    if not isinstance(repos, dict):
        raise ConfigError('"repos" must be an object keyed by repository name')
    for name, entry in repos.items():
        if name.startswith("_"):
            continue
        cfg["repos"][name.lower()] = _mission_entry(entry, "repos." + name, manual=False)
    for i, entry in enumerate(_list(raw, "manual")):
        cfg["manual"].append(_mission_entry(entry, "manual[%d]" % i, manual=True))
    for i, entry in enumerate(_list(raw, "learning")):
        where = "learning[%d]" % i
        if not isinstance(entry, dict):
            raise ConfigError("%s must be an object" % where)
        _check_keys(entry, {"title", "note"}, where)
        cfg["learning"].append({"title": _text(entry, "title", where, required=True),
                                "note": _text(entry, "note", where)})
    for i, entry in enumerate(_list(raw, "achievements")):
        where = "achievements[%d]" % i
        if not isinstance(entry, dict):
            raise ConfigError("%s must be an object" % where)
        _check_keys(entry, {"badge", "text"}, where)
        cfg["achievements"].append({"badge": _text(entry, "badge", where, required=True),
                                    "text": _text(entry, "text", where, required=True)})
    return cfg


def load_config(path: str) -> dict:
    """Read profile.json. A missing file means "everything automatic"."""
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return normalize_config({})
    except json.JSONDecodeError as exc:
        raise ConfigError("not valid JSON (line %d, column %d): %s" % (exc.lineno, exc.colno, exc.msg))
    except (OSError, UnicodeError) as exc:
        raise ConfigError("could not be read: %s" % exc)
    return normalize_config(raw)


# --------------------------------------------------------------------------- #
# Missions
# --------------------------------------------------------------------------- #

@dataclasses.dataclass
class Mission:
    title: str
    short: str
    blurb: str
    url: str  # empty for classified (no link) projects
    status: str  # "active" | "complete"
    tier: int  # 1..5
    tag: str
    pushed: str  # ISO timestamp, empty when unknown
    classified: bool = False


def one_line(text: object) -> str:
    return " ".join(str(text).split())


def clip(text: str, limit: int) -> str:
    """Shorten to `limit` characters, cutting at a word boundary when one is close."""
    text = one_line(text)
    if len(text) <= limit:
        return text
    cut = text[: limit - 3]
    if text[limit - 3] != " ":  # mid-word: back up to the last complete word
        head = cut.rpartition(" ")[0]
        if len(head) >= limit // 2:
            cut = head
    return cut.rstrip(" ,;:-\u2013\u2014") + "..."


def auto_title(name: str) -> str:
    """'roster-craft-suite' -> 'Roster Craft Suite'; keeps 'POS' and 'Mahal' as written."""
    words = [w for w in re.split(r"[-_\s]+", name) if w]
    out = []
    for i, word in enumerate(words):
        if word != word.lower() or (i and word in SMALL_WORDS):
            out.append(word)
        else:
            out.append(word[:1].upper() + word[1:])
    return " ".join(out) or name


def first_word(title: str) -> str:
    words = title.split()
    return words[0].lower() if words else ""


def auto_tier(size: int) -> int:
    """Difficulty from code size in bytes, 1 (tiny) to 5 (big)."""
    for tier, limit in enumerate((20_000, 80_000, 250_000, 700_000), start=1):
        if size < limit:
            return tier
    return 5


def repo_size(node: dict) -> int:
    edges = (node.get("languages") or {}).get("edges") or []
    return sum(e.get("size", 0) for e in edges if isinstance(e, dict))


def parse_time(value: object) -> "datetime.datetime | None":
    try:
        parsed = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed


def decide_status(forced: str, pushed: object, archived: bool,
                  now: datetime.datetime, active_days: int) -> str:
    if forced in ("active", "complete"):
        return forced
    if archived:
        return "complete"
    when = parse_time(pushed)
    if when is None:
        return "complete"  # no sign of activity: do not claim it is in progress
    return "active" if (now - when).days <= active_days else "complete"


def build_missions(u: dict, login: str, cfg: dict, now: datetime.datetime,
                   private_info: "dict | None" = None) -> list:
    """All missions, active first (classified first, then newest push)."""
    private_info = private_info or {}
    hidden = {n.lower() for n in cfg["exclude"]} | {login.lower()}
    missions: list[Mission] = []
    public_names: set[str] = set()
    for node in (u.get("repositories") or {}).get("nodes") or []:
        name = node.get("name")
        if not name:
            continue
        public_names.add(name.lower())
        if name.lower() in hidden:
            continue
        ov = cfg["repos"].get(name.lower(), EMPTY_ENTRY)
        title = ov["title"] or auto_title(name)
        language = ((node.get("primaryLanguage") or {}).get("name") or "").lower()
        missions.append(Mission(
            title=title,
            short=(ov["short"] or first_word(title)).lower(),
            # your words win, then the repo description, then the fallback
            blurb=ov["blurb"] or one_line(node.get("description") or "") or ov["fallback"],
            url=node.get("url") or "https://github.com/%s/%s" % (login, name),
            status=decide_status(ov["status"], node.get("pushedAt"),
                                 bool(node.get("isArchived")), now, cfg["active_days"]),
            tier=ov["difficulty"] or auto_tier(repo_size(node)),
            tag=language,
            pushed=node.get("pushedAt") or "",
        ))
    for entry in cfg["manual"]:
        names = {entry["repo"].split("/")[-1].lower(),
                 entry["url"].rstrip("/").split("/")[-1].lower(),
                 re.sub(r"[^a-z0-9]+", "-", entry["title"].lower()).strip("-")} - {""}
        if names & public_names:
            continue  # it went public: the real repo already shows up on its own
        info = private_info.get(entry["repo"].lower()) if entry["repo"] else None
        pushed, archived = info if info else ("", False)
        if entry["status"] != "auto":
            status = entry["status"]
        elif info:
            status = decide_status("auto", pushed, archived, now, cfg["active_days"])
        else:
            status = "active"  # nothing to go on: assume it is being worked on
        missions.append(Mission(
            title=entry["title"],
            short=(entry["short"] or first_word(entry["title"])).lower(),
            blurb=entry["blurb"] or entry["fallback"],
            url=entry["url"],
            status=status,
            tier=entry["difficulty"] or 3,
            tag=entry["tag"],
            pushed=pushed,
            classified=not entry["url"],
        ))
    missions.sort(key=lambda m: m.pushed, reverse=True)  # stable: newest first
    missions.sort(key=lambda m: (m.status != "active", not m.classified))
    return missions


# --------------------------------------------------------------------------- #
# README blocks
# --------------------------------------------------------------------------- #

def _badge(label: str, color: str, alt: str) -> str:
    return "![%s](https://img.shields.io/badge/%s-%s?style=flat-square&labelColor=0a0e17)" % (
        alt, label.replace(" ", "%20"), color)


BADGE_ACTIVE = _badge("IN PROGRESS", "FFB000", "In progress")
BADGE_DONE = _badge("COMPLETE", "00FF41", "Complete")
BADGE_CLASSIFIED = _badge("CLASSIFIED", "FF2BD6", "Classified")
BADGE_UNLOCKED = _badge("UNLOCKED", "00FF41", "Unlocked")
BADGE_STANDBY = _badge("STANDBY", "8A9BB5", "Standby")


def md_text(text: str) -> str:
    """Make arbitrary text safe inside a markdown table cell."""
    escaped = html.escape(one_line(text), quote=False)
    return re.sub(r"([\\`*_\[\]|])", r"\\\1", escaped)


def join_names(names: list, limit: int = 5) -> str:
    names = [md_text(n) for n in names]
    if len(names) > limit:
        names = names[:limit] + ["%d more" % (len(names) - limit)]
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def difficulty_cell(tier: int) -> str:
    return "`HIGH`" if tier >= 5 else "`%s%s`" % ("★" * tier, "☆" * (5 - tier))


def mission_row(m: Mission) -> str:
    if m.url:
        name = "[**%s**](%s)" % (md_text(m.title), m.url)
    else:
        name = "**%s** %s" % (md_text(m.title), BADGE_CLASSIFIED)
    if m.blurb:
        name += "<br /><sub>%s</sub>" % md_text(clip(m.blurb, 90))
    status = BADGE_ACTIVE if m.status == "active" else BADGE_DONE
    return "| %s | %s | %s | `+%d XP` |" % (name, difficulty_cell(m.tier), status, m.tier * 100)


def render_missions(missions: list, cfg: dict) -> str:
    rows = [mission_row(m) for m in missions[: cfg["max_missions"]]]
    if not rows:
        rows = ["| *No missions yet* | | | |"]
    return "\n".join(["| MISSION | DIFFICULTY | STATUS | REWARD |", "| :-- | :-- | :-- | :-- |"] + rows)


def render_achievements(missions: list, cfg: dict) -> str:
    done = [m.title for m in missions if m.status == "complete"]
    active = [m.title for m in missions if m.status == "active"]
    rows = [("First Boot", "Wrote your first line of code", BADGE_UNLOCKED)]
    if len(done) >= 3:
        rows.append(("Data Dump", "Shipped %d projects: %s" % (len(done), join_names(done)), BADGE_UNLOCKED))
    else:
        rows.append(("Data Dump", "Ship 3 projects (%d so far)" % len(done), BADGE_ACTIVE))
    for extra in cfg["achievements"]:
        rows.append((extra["badge"], extra["text"].replace("|", "\\|"), BADGE_UNLOCKED))
    if active:
        rows.append(("Mission Control", "Running %d active mission%s: %s"
                     % (len(active), "" if len(active) == 1 else "s", join_names(active)), BADGE_ACTIVE))
    else:
        rows.append(("Mission Control", "No active missions right now", BADGE_STANDBY))
    lines = ["| BADGE | UNLOCK CONDITION | STATUS |", "| :-- | :-- | :-- |"]
    lines += ["| **%s** | %s | %s |" % (md_text(b), text, badge) for b, text, badge in rows]
    return "\n".join(lines)


def replace_block(text: str, name: str, body: str) -> "str | None":
    """Swap what sits between <!-- NAME:START --> and <!-- NAME:END -->."""
    start, end = "<!-- %s:START -->" % name, "<!-- %s:END -->" % name
    if text.count(start) != 1 or text.count(end) != 1:
        return None
    i, j = text.index(start) + len(start), text.index(end)
    if j < i:
        return None
    return text[:i] + "\n\n" + body.strip("\n") + "\n\n" + text[j:]


# --------------------------------------------------------------------------- #
# Banner tagline
# --------------------------------------------------------------------------- #

BANNER_RE = re.compile(r"(<!--M:START-->).*?(<!--M:END-->)", re.S)
TAGLINE_LIMIT = 44


def update_banner(svg: str, missions: list) -> "str | None":
    used: list[str] = []
    for m in missions:
        if m.status != "active":
            continue
        if used and len(" // ".join(used + [m.short])) > TAGLINE_LIMIT:
            break
        used.append(m.short)
    label = " // ".join(used) or "standing by"
    if len(BANNER_RE.findall(svg)) != 1:
        return None
    return BANNER_RE.sub(lambda match: match.group(1) + html.escape(label) + match.group(2), svg)


# --------------------------------------------------------------------------- #
# Current focus panel
# --------------------------------------------------------------------------- #

FOCUS_STYLE = """  <style>
    .mono { font-family: 'Courier New', ui-monospace, Menlo, Consolas, monospace; }
    .ln { opacity: 0; animation: ln .35s ease-out forwards; }
    @keyframes ln { from { opacity: 0; transform: translateX(-6px); } to { opacity: 1; transform: none; } }
    .blink { animation: blink 1s steps(2, start) infinite; }
    @keyframes blink { to { visibility: hidden; } }
    .pulse { animation: pulse 2s ease-in-out infinite; }
    @keyframes pulse { 0%, 100% { opacity: 1; } 50% { opacity: .3; } }
    .sync { animation: sync 2.4s linear infinite; }
    @keyframes sync { from { transform: translateX(-120px); } to { transform: translateX(260px); } }
    @media (prefers-reduced-motion: reduce) {
      .ln { opacity: 1; animation: none; }
      .blink, .pulse, .sync { animation: none; }
    }
  </style>
"""

FOCUS_DEFS = """  <defs>
    <linearGradient id="edge" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0" stop-color="#00F2FF"/><stop offset="1" stop-color="#FF2BD6"/>
    </linearGradient>
    <pattern id="scan" width="4" height="4" patternUnits="userSpaceOnUse">
      <rect width="4" height="1" fill="#000" fill-opacity=".22"/>
    </pattern>
    <filter id="glow" x="-20%" y="-60%" width="140%" height="220%">
      <feGaussianBlur stdDeviation="3" result="b"/>
      <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>
    </filter>
  </defs>
"""


def esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def render_focus(missions: list, cfg: dict, login: str) -> str:
    building = [m for m in missions if m.status == "active"][: cfg["focus_max"]]
    learning = cfg["learning"]
    palette = [CYAN, MAGENTA, GREEN]
    clock = [0.2]
    bars = [0]

    def delay() -> str:
        value = clock[0]
        clock[0] += 0.35
        return "%.2f" % value

    def command(y: int, text: str) -> str:
        return ('    <text class="ln" style="animation-delay:%ss" x="36" y="%d"><tspan fill="%s">$</tspan>'
                '<tspan fill="%s"> %s</tspan></text>\n' % (delay(), y, GREEN, TEXT, esc(text)))

    def bar(y: int, color: str, label: str) -> str:
        bars[0] += 1
        return ('      <rect x="%d" y="%d" width="%d" height="18" rx="3" fill="%s"/>\n'
                '      <svg x="%d" y="%d" width="%d" height="18"><rect class="sync" x="0" y="0" width="110" '
                'height="18" fill="%s" fill-opacity=".35" style="animation-delay:-%.1fs"/></svg>\n'
                '      <text x="%d" y="%d" font-size="11" letter-spacing="2" text-anchor="middle" fill="%s">%s</text>\n'
                % (FOCUS_BAR_X, y - 13, FOCUS_BAR_W, PANEL,
                   FOCUS_BAR_X, y - 13, FOCUS_BAR_W, color, bars[0] * 0.6,
                   FOCUS_BAR_X + FOCUS_BAR_W // 2, y + 1, color, label))

    body = [command(80, "cat ./building")]
    y = 110
    if not building:
        body.append('    <text class="ln" style="animation-delay:%ss" x="56" y="%d" fill="%s">'
                    '&gt; no active missions, standing by</text>\n' % (delay(), y, MUTED))
        y += 28
    for i, m in enumerate(building):
        title = clip(m.title, 44)
        tag = "// " + m.tag if m.tag else ""
        tag_svg = ""
        if tag and 56 + 10 * (len(title) + 2) + 12 + 8.2 * len(tag) <= FOCUS_TEXT_LIMIT:
            tag_svg = ' <tspan font-size="12" fill="%s">%s</tspan>' % (MUTED, esc(tag))
        color = TEXT if m.classified else palette[i % len(palette)]
        label, status_color = ("CLASSIFIED", MAGENTA) if m.classified else ("IN PROGRESS", AMBER)
        body.append('    <g class="ln" style="animation-delay:%ss">\n'
                    '      <text x="56" y="%d" fill="%s">&gt; %s%s</text>\n%s    </g>\n'
                    % (delay(), y, color, esc(title), tag_svg, bar(y, status_color, label)))
        y += 28
    last = y - 28
    if learning:
        y += 14
        body.append(command(y, "cat ./learning"))
        y += 30
        for item in learning:
            title = clip(item["title"], 44)
            note_x = max(260, 56 + 10 * (len(title) + 2) + 24)
            room = int((FOCUS_TEXT_LIMIT - note_x) / 8.8)
            note = ""
            if item["note"] and room >= 12:  # a shorter stub would just look broken
                note = '      <text x="%d" y="%d" font-size="13" fill="%s">%s</text>\n' % (
                    note_x, y, MUTED, esc(clip(item["note"], room)))
            body.append('    <g class="ln" style="animation-delay:%ss">\n'
                        '      <text x="56" y="%d" fill="%s">&gt; %s</text>\n%s%s    </g>\n'
                        % (delay(), y, GREEN, esc(title), note, bar(y, GREEN, "LEVELING UP")))
            last = y
            y += 28
    prompt = last + 42
    height = prompt + 48
    body.append('    <text class="ln" style="animation-delay:%ss" x="36" y="%d"><tspan fill="%s">$</tspan>'
                '<tspan fill="%s"> </tspan><tspan class="blink" fill="%s">_</tspan></text>\n'
                % (delay(), prompt, GREEN, TEXT, CYAN))

    parts = ["Terminal panel for %s." % login]
    parts.append("Building: %s." % (", ".join(
        m.title + (" (classified)" if m.classified else "") for m in building) or "nothing active"))
    if learning:
        parts.append("Learning: %s." % ", ".join(i["title"] for i in learning))
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 900 %(h)d" width="900" height="%(h)d" '
        'role="img" aria-labelledby="t d">\n'
        '  <title id="t">Current focus</title>\n'
        '  <desc id="d">%(desc)s</desc>\n%(defs)s%(style)s'
        '  <rect width="900" height="%(h)d" rx="10" fill="#0a0e17"/>\n'
        '  <rect x=".5" y=".5" width="899" height="%(h1)d" rx="10" fill="none" stroke="#1d2a3d"/>\n'
        '  <rect x="30" y="0" width="840" height="2" fill="url(#edge)" filter="url(#glow)"/>\n'
        '  <g class="mono">\n'
        '    <circle cx="36" cy="29" r="4" fill="#FF2BD6"/>\n'
        '    <circle cx="50" cy="29" r="4" fill="#FFB000"/>\n'
        '    <circle class="pulse" cx="64" cy="29" r="4" fill="#00FF41" filter="url(#glow)"/>\n'
        '    <text x="82" y="34" font-size="14" letter-spacing="3" fill="#8A9BB5">// CURRENT FOCUS</text>\n'
        '    <text x="870" y="34" font-size="11" letter-spacing="2" text-anchor="end" fill="#8A9BB5">sanad@night-city:~</text>\n'
        '  </g>\n'
        '  <rect x="30" y="48" width="840" height="1" fill="#1d2a3d"/>\n'
        '  <g class="mono" font-size="15" letter-spacing="1">\n%(body)s  </g>\n'
        '  <rect width="900" height="%(h)d" rx="10" fill="url(#scan)"/>\n'
        '</svg>\n'
    ) % {"h": height, "h1": height - 1, "desc": esc(" ".join(parts)),
         "defs": FOCUS_DEFS, "style": FOCUS_STYLE, "body": "".join(body)}


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #

def _read(path: str) -> "str | None":
    try:
        with open(path, encoding="utf-8", newline="") as f:
            return f.read()
    except FileNotFoundError:
        return None


def _write_if_changed(path: str, new: str) -> bool:
    if _read(path) == new:
        return False
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(new)
    return True


def sync(u: dict, login: str, root: str, now: "datetime.datetime | None" = None,
         lookup_private: "Callable[[str], tuple | None] | None" = None) -> list:
    """Rewrite the generated sections under `root`. Returns the files changed.

    Raises ConfigError (before touching anything) when profile.json is unusable,
    so a typo can never wipe the profile.
    """
    try:
        cfg = load_config(os.path.join(root, "profile.json"))
    except ConfigError as exc:
        raise ConfigError("profile.json: %s" % exc) from None
    now = now or datetime.datetime.now(datetime.timezone.utc)
    info = {}
    if lookup_private:
        for entry in cfg["manual"]:
            if entry["repo"]:
                found = lookup_private(entry["repo"])
                if found:
                    info[entry["repo"].lower()] = found
    missions = build_missions(u, login, cfg, now, info)
    changed = []

    readme_path = os.path.join(root, "README.md")
    readme = _read(readme_path)
    if readme is None:
        warn("README.md not found; mission board skipped")
    else:
        text = readme
        for name, body in (("MISSIONS", render_missions(missions, cfg)),
                           ("ACHIEVEMENTS", render_achievements(missions, cfg))):
            result = replace_block(text, name, body)
            if result is None:
                warn("README.md needs exactly one <!-- %s:START --> / <!-- %s:END --> pair; skipped" % (name, name))
            else:
                text = result
        if _write_if_changed(readme_path, text):
            changed.append("README.md")

    assets = os.path.join(root, "assets")
    os.makedirs(assets, exist_ok=True)
    if _write_if_changed(os.path.join(assets, "focus.svg"), render_focus(missions, cfg, login)):
        changed.append("assets/focus.svg")

    banner_path = os.path.join(assets, "banner.svg")
    banner = _read(banner_path)
    if banner is not None:
        updated = update_banner(banner, missions)
        if updated is None:
            warn("assets/banner.svg needs exactly one <!--M:START--> / <!--M:END--> pair; skipped")
        elif _write_if_changed(banner_path, updated):
            changed.append("assets/banner.svg")
    return changed
