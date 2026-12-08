"""Pulls game logs and tonight's schedule from stats.nba.com (via nba_api), with a daily disk cache."""
import json
import re
import time
import unicodedata
import warnings
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
from nba_api.stats.endpoints import playergamelogs, scoreboardv2
from nba_api.stats.static import players, teams

warnings.filterwarnings("ignore", category=DeprecationWarning)

CACHE = Path(__file__).parent / "data" / "cache"
CACHE.mkdir(parents=True, exist_ok=True)
TIMEOUT = 30
_last_call = 0.0


def _throttle():
    # stats.nba.com blocks rapid-fire requests
    global _last_call
    wait = 0.7 - (time.time() - _last_call)
    if wait > 0:
        time.sleep(wait)
    _last_call = time.time()


def _fetch(make, tries: int = 4):
    """Call an nba_api endpoint, retrying - stats.nba.com times out a lot."""
    for attempt in range(tries):
        _throttle()
        try:
            return make().get_data_frames()[0]
        except Exception:
            if attempt == tries - 1:
                raise
            time.sleep(5 * (attempt + 1))


def season_for(d: date) -> str:
    start = d.year if d.month >= 10 else d.year - 1
    return f"{start}-{(start + 1) % 100:02d}"


def prev_season(season: str) -> str:
    start = int(season[:4]) - 1
    return f"{start}-{(start + 1) % 100:02d}"


def _norm(name: str) -> str:
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return "".join(c for c in name.lower() if c.isalnum() or c == " ").replace("  ", " ").strip()


def find_player(name: str) -> dict:
    target = _norm(name)
    matches = [p for p in players.get_players() if _norm(p["full_name"]) == target]
    if not matches:
        # allow "Giannis" or a last name if it is unambiguous among active players
        matches = [p for p in players.get_active_players() if target in _norm(p["full_name"])]
    active = [p for p in matches if p["is_active"]]
    matches = active or matches
    if len(matches) != 1:
        found = ", ".join(p["full_name"] for p in matches[:5]) or "nobody"
        raise LookupError(f"'{name}' matched {found}; use the full name")
    return matches[0]


KEEP = ["PLAYER_ID", "PLAYER_NAME", "TEAM_ABBREVIATION", "GAME_ID", "GAME_DATE", "MATCHUP", "MIN",
        "PTS", "REB", "AST", "STL", "BLK", "FG3M"]
_league: dict[str, pd.DataFrame] = {}


def league_logs(season: str, fresh: bool = False) -> pd.DataFrame:
    """Every player's game rows for a season, one request. Past seasons cached forever, current for the day."""
    if season in _league and not fresh:
        return _league[season]
    is_current = season == season_for(date.today())
    path = CACHE / f"league_{season}_{date.today().isoformat() if is_current else 'final'}.csv"
    if path.exists() and not fresh:
        df = pd.read_csv(path, dtype={"GAME_ID": str})
    else:
        df = _fetch(lambda: playergamelogs.PlayerGameLogs(season_nullable=season, timeout=60))[KEEP]
        df.to_csv(path, index=False)
    df = df.rename(columns={"GAME_ID": "Game_ID"})
    df["date"] = pd.to_datetime(df["GAME_DATE"]).dt.date
    _league[season] = df.sort_values("date", ascending=False).reset_index(drop=True)
    return _league[season]


def game_log(player_id: int, season: str, fresh: bool = False) -> pd.DataFrame:
    """One player's games, newest first."""
    ll = league_logs(season, fresh)
    return ll[ll["PLAYER_ID"] == player_id].reset_index(drop=True)


def _scoreboard(d: date) -> dict:
    """{'teams': {abbr: 'AWAY@HOME'}, 'tips': {'AWAY@HOME': 'HH:MM' 24h ET}} for date d."""
    path = CACHE / f"scoreboard2_{d.isoformat()}.json"
    if path.exists():
        return json.loads(path.read_text())
    sb = _fetch(lambda: scoreboardv2.ScoreboardV2(game_date=d.isoformat(), timeout=TIMEOUT))
    by_id = {t["id"]: t["abbreviation"] for t in teams.get_teams()}
    out = {"teams": {}, "tips": {}}
    for _, g in sb.drop_duplicates("GAME_ID").iterrows():
        home, away = by_id[g["HOME_TEAM_ID"]], by_id[g["VISITOR_TEAM_ID"]]
        game = f"{away}@{home}"
        out["teams"][home] = out["teams"][away] = game
        m = re.match(r"\s*(\d{1,2}):(\d{2})\s*([ap]m)", str(g["GAME_STATUS_TEXT"]), re.I)   # "7:30 pm ET"
        if m:
            h = int(m[1]) % 12 + (12 if m[3].lower() == "pm" else 0)
            out["tips"][game] = f"{h:02d}:{m[2]}"
    path.write_text(json.dumps(out))
    return out


def games_on(d: date) -> dict:
    """team abbreviation -> 'AWAY@HOME' for every game on date d."""
    return _scoreboard(d)["teams"]


def tip_times(d: date) -> dict:
    """'AWAY@HOME' -> tip-off as an aware datetime in ET (games already underway are left out)."""
    et = ZoneInfo("America/New_York")
    return {g: datetime.combine(d, datetime.strptime(t, "%H:%M").time(), tzinfo=et)
            for g, t in _scoreboard(d)["tips"].items()}


def current_team(log: pd.DataFrame) -> str | None:
    return None if log.empty else log.iloc[0]["MATCHUP"].split()[0]


def parse_date(s: str | None) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date() if s else date.today()
