"""Official NBA injury report (the league's PDF), parsed to {normalized player name: (status, reason)}."""
import io
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import requests
from pypdf import PdfReader

from nba_data import _norm

URL = "https://ak-static.cms.nba.com/referee/injury/Injury-Report_{d}_{t}.pdf"
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://official.nba.com/"}
STATUSES = {"Out", "Doubtful", "Questionable", "Probable", "Available"}
SUFFIXES = {"jr.", "sr.", "ii", "iii", "iv", "v"}
PARTICLES = {"da", "de", "del", "der", "di", "la", "le", "van", "von", "st."}
ET = ZoneInfo("America/New_York")
_cache: dict[date, tuple[str, dict]] = {}


def _report_times(d: date):
    """Report stamps to try, newest first: now (ET) for today, end of day for past dates. 15-minute steps."""
    now = datetime.now(ET)
    t = now if d == now.date() else datetime(d.year, d.month, d.day, 23, 45, tzinfo=ET)
    t = t.replace(minute=t.minute - t.minute % 15, second=0, microsecond=0)
    while t.date() == d:
        yield t
        t -= timedelta(minutes=15)


def _parse(pdf: bytes) -> dict:
    tokens = []
    for page in PdfReader(io.BytesIO(pdf)).pages:
        tokens += page.extract_text().split()
    out = {}
    for i, tok in enumerate(tokens):
        if not tok.endswith(",") or len(tok) < 2:
            continue
        # last name: "Smith Jr.," or "da Silva," pulls in the word before it
        last = [tok[:-1]]
        if last[0].lower() in SUFFIXES or (i > 0 and tokens[i - 1].lower() in PARTICLES):
            last.insert(0, tokens[i - 1])
        first, j = [], i + 1
        while j < len(tokens) and tokens[j] not in STATUSES and len(first) < 3:
            first.append(tokens[j])
            j += 1
        if j >= len(tokens) or tokens[j] not in STATUSES or not first:
            continue
        reason, k = [], j + 1
        while k < len(tokens) and not tokens[k].endswith(",") and len(reason) < 8:
            reason.append(tokens[k])
            k += 1
        reason = " ".join(reason).replace("Injury/Illness - ", "").split()[:4]   # rest bleeds into next team
        out[_norm(" ".join(first + last))] = (tokens[j], " ".join(reason))
    return out


def report(d: date) -> tuple[str, dict]:
    """(report stamp like '01:30PM', {name: (status, reason)}). Empty dict if it can't be fetched."""
    if d in _cache:
        return _cache[d]
    try:
        for t in _report_times(d):
            stamp = t.strftime("%I_%M%p")
            r = requests.get(URL.format(d=d.isoformat(), t=stamp), headers=HEADERS, timeout=15)
            if r.status_code == 200 and r.content.startswith(b"%PDF"):
                _cache[d] = (stamp.replace("_", ":"), _parse(r.content))
                return _cache[d]
        print(f"  no injury report found for {d}", file=sys.stderr)
    except Exception as ex:  # never let the injury report kill the night
        print(f"  injury report failed: {ex}", file=sys.stderr)
    _cache[d] = ("", {})
    return _cache[d]


def status(injuries: dict, player: str) -> tuple[str, str]:
    """('Questionable', 'Left Knee Injury') or ('', '') if he's not on the report."""
    key = _norm(player)
    if key in injuries:
        return injuries[key]
    bare = " ".join(w for w in key.split() if w not in SUFFIXES)   # "Jabari Smith Jr" vs "Jabari Smith"
    for name, s in injuries.items():
        if " ".join(w for w in name.split() if w not in SUFFIXES) == bare:
            return s
    return "", ""
