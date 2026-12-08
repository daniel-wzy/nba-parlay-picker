"""The dumb model: shrunk hit rate, back-to-back penalty, break-even comparison, tags."""
from dataclasses import dataclass
from datetime import timedelta

import pandas as pd

# --- knobs -------------------------------------------------------------------
RECENT_GAMES = 20        # "last 15 to 20 games"
PRIOR_WEIGHT = 10        # last season's rate counts as this many fake games
PRIOR_MIN_GAMES = 10     # need this many last-season games to trust it as the prior
FALLBACK_PRIOR = 0.5     # rookies / no history: books set lines near the median
FALLBACK_WEIGHT = 4
B2B_PENALTY = 0.04       # league-wide drop on the 2nd night of a back-to-back (the prior)
B2B_PRIOR_WEIGHT = 8     # his own B2B drop needs this many B2B games to count half
B2B_PROVEN_GAMES = 6     # B2B legs can still be Safety if he has this many B2B games...
B2B_PROVEN_RATE = 0.70   # ...and hit tonight's line in at least this share of them
B2B_HARD_BLOCK = False   # True = old rule: never Safety on a B2B, no matter what
BENCH_MINUTES = 24       # avg minutes over last 10 below this = bench guy

INJURY_SKIP = {"Out", "Doubtful"}            # dropped from scan, always Skip in slate
INJURY_NO_SAFETY = {"Questionable"}          # listed, but can't be Safety until the report upgrades him

SAFETY_MIN_PROB = 0.65
SAFETY_MIN_EDGE = 0.04
CRAZY_MIN_ODDS = 100     # plus money
CRAZY_MIN_EDGE = 0.05

# scan picks the line whose model % is closest to SCAN_SWEET inside [SCAN_MIN, SCAN_MAX].
# Safer lines than SCAN_MAX get priced at -500 to -1000+ by DK, so there's no value left in them.
SCAN_MIN = 0.65
SCAN_SWEET = 0.72        # needs DK around -210 or better
SCAN_MAX = 0.82          # needs DK around -355 or better
SCAN_MARKETS = ["PTS", "REB", "AST", "PR", "PA", "RA", "PRA", "DD"]   # no 3PM: never Safety
SCAN_TOP = 30            # how many suggestions to print
SCAN_PER_PLAYER = 2
MIN_LINE = {"PTS": 10, "REB": 3, "AST": 3, "PR": 15, "PA": 15, "RA": 8, "PRA": 20}   # lowest milestone worth listing

# --- markets -----------------------------------------------------------------
MARKETS = {
    "PTS": ["PTS"], "REB": ["REB"], "AST": ["AST"], "3PM": ["FG3M"],
    "STL": ["STL"], "BLK": ["BLK"], "SB": ["STL", "BLK"],
    "PR": ["PTS", "REB"], "PA": ["PTS", "AST"], "RA": ["REB", "AST"], "PRA": ["PTS", "REB", "AST"],
    "DD": None, "TD": None,
}
ALIASES = {
    "POINTS": "PTS", "REBOUNDS": "REB", "ASSISTS": "AST", "THREES": "3PM", "3PT": "3PM", "3S": "3PM",
    "P+R": "PR", "PTS+REB": "PR", "P+A": "PA", "PTS+AST": "PA", "R+A": "RA", "REB+AST": "RA",
    "P+R+A": "PRA", "PTS+REB+AST": "PRA", "S+B": "SB", "STOCKS": "SB",
    "DOUBLE-DOUBLE": "DD", "DOUBLEDOUBLE": "DD", "TRIPLE-DOUBLE": "TD", "TRIPLEDOUBLE": "TD",
}


def norm_market(m: str) -> str:
    m = m.strip().upper().replace(" ", "")
    m = ALIASES.get(m, m)
    if m not in MARKETS:
        raise ValueError(f"unknown market '{m}'. Use one of: {', '.join(MARKETS)}")
    return m


def parse_line(line: str, side: str, market: str) -> tuple[float, str]:
    """'12+' -> (11.5, over). '11.5' + under -> (11.5, under). DD/TD need no line."""
    side = (side or "over").strip().lower()
    if market in ("DD", "TD"):
        return 0.5, "over"   # stat is 1/0 so "over 0.5" = it happened
    line = str(line).strip()
    if line.endswith("+"):
        return float(line[:-1]) - 0.5, "over"
    return float(line), "under" if side.startswith("u") else "over"


def stat_value(game: pd.Series, market: str) -> float:
    if market in ("DD", "TD"):
        tens = sum(game[c] >= 10 for c in ("PTS", "REB", "AST", "STL", "BLK"))
        return float(tens >= (2 if market == "DD" else 3))
    return float(sum(game[c] for c in MARKETS[market]))


def stat_series(log: pd.DataFrame, market: str) -> pd.Series:
    if market in ("DD", "TD"):
        tens = (log[["PTS", "REB", "AST", "STL", "BLK"]] >= 10).sum(axis=1)
        return (tens >= (2 if market == "DD" else 3)).astype(float)
    return log[MARKETS[market]].sum(axis=1).astype(float)


def grade(value: float, line: float, side: str) -> str:
    if value == line:
        return "PUSH"
    return "HIT" if (value > line) == (side == "over") else "MISS"


def hit_rate(log: pd.DataFrame, market: str, line: float, side: str) -> tuple[int, int]:
    """(hits, decided games) - pushes are dropped."""
    if log.empty:
        return 0, 0
    v = stat_series(log, market)
    hits = int((v > line).sum() if side == "over" else (v < line).sum())
    return hits, int((v != line).sum())


def break_even(odds: int) -> float:
    return 100 / (odds + 100) if odds > 0 else -odds / (-odds + 100)


def decimal_odds(odds: int) -> float:
    return 1 + (odds / 100 if odds > 0 else 100 / -odds)


def american(prob: float) -> int:
    """American odds whose break-even is prob."""
    return round(-100 * prob / (1 - prob)) if prob >= 0.5 else round(100 * (1 - prob) / prob)


def odds_to_beat(prob: float) -> int:
    """Worst DK price that still makes this a Safety-grade edge."""
    return american(prob - SAFETY_MIN_EDGE)


@dataclass
class Leg:
    player: str
    market: str
    line_text: str
    line: float
    side: str
    odds: int
    team: str = ""
    game: str = ""
    recent: str = ""          # "14/20"
    prior: str = ""           # "61% LY"
    prob: float = 0.0
    be: float = 0.0
    edge: float = 0.0
    b2b: bool = False
    b2b_record: str = ""      # "5/7" hits on past 2nd nights vs tonight's line
    b2b_adj: float = 0.0      # what the B2B did to the probability
    b2b_proven: bool = False
    bench: bool = False
    avg_min: float = 0.0
    tag: str = ""
    why: str = ""             # reason it isn't Safety despite the numbers
    golden: str = ""          # "★ 4-0" style history record
    injury: str = ""          # status on the official report, e.g. "Questionable"
    note: str = ""


def b2b_split(logs: list[pd.DataFrame], market: str, line: float, side: str) -> tuple[tuple, tuple]:
    """((hits, games) on 2nd nights of back-to-backs, (hits, games) otherwise)."""
    logs = [l for l in logs if not l.empty]
    if not logs:
        return (0, 0), (0, 0)
    games = pd.concat(logs, ignore_index=True).drop_duplicates("Game_ID").sort_values("date").reset_index(drop=True)
    dates = list(games["date"])
    second = [False] + [(b - a).days == 1 for a, b in zip(dates, dates[1:])]
    rested = [not s for s in second]
    return hit_rate(games[second], market, line, side), hit_rate(games[rested], market, line, side)


def evaluate(leg: Leg, cur: pd.DataFrame, last: pd.DataFrame, slate_date, older: pd.DataFrame | None = None,
             injury: str = "") -> Leg:
    leg.injury = injury
    before = cur[cur["date"] < slate_date] if not cur.empty else cur
    recent = before.head(RECENT_GAMES)
    h, n = hit_rate(recent, leg.market, leg.line, leg.side)
    ph, pn = hit_rate(last, leg.market, leg.line, leg.side)
    if pn >= PRIOR_MIN_GAMES:
        prior, k = ph / pn, PRIOR_WEIGHT
        leg.prior = f"{prior:.0%} LY"
    else:
        prior, k = FALLBACK_PRIOR, FALLBACK_WEIGHT
        leg.prior = "none"
    leg.recent = f"{h}/{n}"
    p = (h + k * prior) / (n + k)

    if not before.empty:
        leg.b2b = before.iloc[0]["date"] == slate_date - timedelta(days=1)
        leg.avg_min = float(before.head(10)["MIN"].mean())
        leg.bench = leg.avg_min < BENCH_MINUTES
    if leg.b2b:
        (bh, bn), (rh, rn) = b2b_split([before, last, older if older is not None else pd.DataFrame()],
                                       leg.market, leg.line, leg.side)
        league = -B2B_PENALTY if leg.side == "over" else B2B_PENALTY
        own = (bh / bn - rh / rn) if bn and rn else 0.0
        adj = (bn * own + B2B_PRIOR_WEIGHT * league) / (bn + B2B_PRIOR_WEIGHT)
        # a B2B can hurt less for some guys, but never helps - "better when tired" is noise
        leg.b2b_adj = min(adj, 0.0) if leg.side == "over" else max(adj, 0.0)
        leg.b2b_record = f"{bh}/{bn}"
        leg.b2b_proven = bn >= B2B_PROVEN_GAMES and bh / bn >= B2B_PROVEN_RATE
        p += leg.b2b_adj
    if n < 5:
        leg.note = "thin sample"

    leg.prob = min(max(p, 0.01), 0.99)
    leg.be = break_even(leg.odds)
    leg.edge = leg.prob - leg.be
    leg.tag, leg.why = tag(leg)
    return leg


def tag(leg: Leg) -> tuple[str, str]:
    if leg.injury in INJURY_SKIP:
        return "Skip", leg.injury
    if leg.prob >= SAFETY_MIN_PROB and leg.edge >= SAFETY_MIN_EDGE:
        blockers = [w for w, bad in (("3PM", leg.market == "3PM"), ("bench", leg.bench),
                                     ("B2B", leg.b2b and (B2B_HARD_BLOCK or not leg.b2b_proven)),
                                     (leg.injury, leg.injury in INJURY_NO_SAFETY)) if bad]
        if not blockers:
            return "Safety", ""
        why = "no Safety: " + "/".join(blockers)
    else:
        why = ""
    if leg.odds >= CRAZY_MIN_ODDS and leg.edge >= CRAZY_MIN_EDGE:
        return "Crazy", why
    return "Skip", why


def safety_slip(legs: list[Leg], size: int = 3) -> list[Leg]:
    """Best-edge Safety legs, one per game."""
    slip, games = [], set()
    for leg in sorted((l for l in legs if l.tag == "Safety"), key=lambda l: l.edge, reverse=True):
        key = leg.game or leg.team or leg.player
        if key not in games:
            slip.append(leg)
            games.add(key)
        if len(slip) == size:
            break
    return slip
