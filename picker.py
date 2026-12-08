"""NBA Parlay Picker - which of tonight's legs beat DraftKings' odds?

    python picker.py scan   [--date YYYY-MM-DD]      -> writes tonight.csv with odds blank
    python picker.py slate  [--file tonight.csv] [--date YYYY-MM-DD]
    python picker.py settle [--date YYYY-MM-DD]
    python picker.py report
"""
import argparse
import json
import sys
import unicodedata
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path

import pandas as pd

import injuries
import model
import nba_data
from model import Leg

ROOT = Path(__file__).parent
LOG = ROOT / "data" / "log.csv"
HISTORY = ROOT / "data" / "history.csv"
LOG_COLS = ["date", "player", "team", "game", "market", "line", "side", "odds", "prob", "break_even", "edge",
            "tag", "why", "golden", "b2b", "bench", "in_slip", "bet", "close_odds", "actual", "result"]


def table(rows: list[list], headers: list[str]) -> str:
    fold = lambda s: unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode()   # Dončić -> Doncic
    cells = [[fold(c) for c in r] for r in [headers] + rows]
    widths = [max(len(r[i]) for r in cells) for i in range(len(headers))]
    fmt = lambda r: "  ".join(c.ljust(w) for c, w in zip(r, widths))
    return "\n".join([fmt(cells[0]), "  ".join("-" * w for w in widths)] + [fmt(r) for r in cells[1:]])


def pct(x: float) -> str:
    return f"{x:.0%}"


def load_history() -> dict:
    """(normalized player, market) -> (wins, losses, most recent line)"""
    if not HISTORY.exists():
        return {}
    h = pd.read_csv(HISTORY, dtype=str, encoding="utf-8-sig").fillna("")
    out = {}
    for _, r in h.iterrows():
        key = (nba_data._norm(r["player"]), r["market"].upper())
        w, l, line = out.get(key, (0, 0, ""))
        out[key] = (w + (r["result"] == "W"), l + (r["result"] == "L"), r["line"] or line)
    return out


def is_golden(history: dict, player: str, market: str) -> bool:
    w, l, _ = history.get((nba_data._norm(player), market), (0, 0, ""))
    return w >= 2 and l == 0


def golden_label(history: dict, player: str, market: str) -> str:
    w, l, _ = history.get((nba_data._norm(player), market), (0, 0, ""))
    if w + l == 0:
        return ""
    return f"* {w}-{l}" if w >= 2 and l == 0 else f"{w}-{l}"


def read_log() -> pd.DataFrame:
    if LOG.exists():
        return pd.read_csv(LOG, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    return pd.DataFrame(columns=LOG_COLS)


# --- tips (for the scheduled planner) ----------------------------------------
def cmd_tips(args):
    """JSON: tonight's games, first tip-off, and when the pregame run should fire."""
    d = nba_data.parse_date(args.date)
    try:
        tips = nba_data.tip_times(d)
    except Exception as ex:   # stats.nba.com down, or it sends an empty page on some no-game days
        print(json.dumps({"date": d.isoformat(), "games": None, "error": f"{type(ex).__name__}: {ex}"[:200]}))
        return
    if not tips:
        print(json.dumps({"date": d.isoformat(), "games": 0}))
        return
    first = min(tips.values())
    print(json.dumps({
        "date": d.isoformat(), "games": len(tips),
        "first_tip_et": first.strftime("%I:%M %p ET"),
        "run_at": (first - timedelta(minutes=args.lead)).isoformat(),
        "tips": {g: t.strftime("%I:%M %p") for g, t in sorted(tips.items(), key=lambda x: x[1])},
    }, indent=1))


def cmd_due(args):
    """Hourly gate for the scheduled task. Prints DUE (once a day), NOT_DUE, or ERROR (once a day)."""
    now = datetime.now(ZoneInfo("America/New_York"))
    marker = lambda kind: ROOT / "data" / "cache" / f"{kind}_{now.date().isoformat()}"
    if marker("pregame").exists():
        print("NOT_DUE already ran today")
        return
    try:
        tips = nba_data.tip_times(now.date())
    except Exception as ex:
        if marker("error").exists():
            print("NOT_DUE schedule still unavailable (already reported)")
        else:
            marker("error").touch()
            print(f"ERROR could not load today's schedule: {type(ex).__name__}")
        return
    if not tips:
        print("NOT_DUE no games today")
        return
    first, last = min(tips.values()), max(tips.values())
    if first - timedelta(minutes=args.lead) <= now < last:
        marker("pregame").touch()
        print(f"DUE first tip {first.strftime('%I:%M %p')} ET, {len(tips)} games")
    else:
        print(f"NOT_DUE first tip {first.strftime('%I:%M %p')} ET")


# --- scan --------------------------------------------------------------------
def best_line(pid, name, market, cur, last, older, slate_date, injury="") -> Leg | None:
    """Milestone with model % closest to SCAN_SWEET inside [SCAN_MIN, SCAN_MAX], or None."""
    recent = cur[cur["date"] < slate_date].head(model.RECENT_GAMES)
    if recent.empty:
        return None
    if market == "DD":
        candidates = [None]
    else:
        top = int(model.stat_series(recent, market).quantile(0.75)) + 1
        candidates = range(top, model.MIN_LINE[market] - 1, -1)
    best = None
    for x in candidates:   # walking down the ladder, the model % only goes up
        line_text = "" if x is None else f"{x}+"
        line, side = model.parse_line(line_text, "over", market)
        leg = model.evaluate(Leg(name, market, line_text or "-", line, side, -110), cur, last, slate_date, older, injury)
        if leg.prob > model.SCAN_MAX:
            break
        if leg.prob >= model.SCAN_MIN and (best is None or
                                           abs(leg.prob - model.SCAN_SWEET) < abs(best.prob - model.SCAN_SWEET)):
            best = leg
    return best


def cmd_scan(args):
    slate_date = nba_data.parse_date(args.date)
    season = nba_data.season_for(slate_date)
    schedule = nba_data.games_on(slate_date)
    if not schedule:
        print(f"No games on {slate_date}.")
        return
    cur = nba_data.league_logs(season)
    last = nba_data.league_logs(nba_data.prev_season(season))
    older = nba_data.league_logs(nba_data.prev_season(nba_data.prev_season(season)))
    before = cur[cur["date"] < slate_date]
    history = load_history()
    stamp, inj = injuries.report(slate_date)

    # who's available: on a team playing tonight, played in one of its last 3 games, not Out/Doubtful
    latest = before.drop_duplicates("PLAYER_ID")          # newest row per player = current team
    roster, ruled_out = [], 0
    for team in schedule:
        team_games = before[before["TEAM_ABBREVIATION"] == team]
        recent_ids = list(dict.fromkeys(team_games["Game_ID"]))[:3]
        played = set(team_games[team_games["Game_ID"].isin(recent_ids)]["PLAYER_ID"])
        for _, r in latest[latest["TEAM_ABBREVIATION"] == team].iterrows():
            if r["PLAYER_ID"] not in played:
                continue
            if injuries.status(inj, r["PLAYER_NAME"])[0] in model.INJURY_SKIP:
                ruled_out += 1
                continue
            roster.append(r)

    picks = []
    for r in roster:
        pid, name, team = int(r["PLAYER_ID"]), r["PLAYER_NAME"], r["TEAM_ABBREVIATION"]
        pc, pl, po = (df[df["PLAYER_ID"] == pid] for df in (before, last, older))
        if pc.head(10)["MIN"].mean() < model.BENCH_MINUTES:
            continue
        status, reason = injuries.status(inj, name)
        flag = f"{status}: {reason}" if status and status != "Available" else ""
        mine = []
        for market in model.SCAN_MARKETS:
            leg = best_line(pid, name, market, pc, pl, po, slate_date, status)
            if leg is None or leg.bench or (leg.b2b and (model.B2B_HARD_BLOCK or not leg.b2b_proven)):
                continue
            leg.team, leg.game = team, schedule[team]
            leg.golden = golden_label(history, name, market)
            usual = history.get((nba_data._norm(name), market), (0, 0, ""))[2]
            if is_golden(history, name, market) and usual and usual != leg.line_text:
                leg.note = f"you usually play {usual}"
            mine.append(leg)
        mine = sorted(mine, key=lambda l: -l.prob)[:model.SCAN_PER_PLAYER]
        # golden picks are always listed when he plays, at your usual line, even if the model is lukewarm
        for market in model.MARKETS:
            if is_golden(history, name, market) and market not in {l.market for l in mine}:
                line_text = history[(nba_data._norm(name), market)][2]
                line, side = model.parse_line(line_text, "over", market)
                leg = model.evaluate(Leg(name, market, line_text or "-", line, side, -110), pc, pl, slate_date, po,
                                     status)
                leg.team, leg.game = team, schedule[team]
                leg.golden = golden_label(history, name, market)
                leg.note = "golden, below scan cut"
                mine.append(leg)
        for leg in mine:
            leg.note = "; ".join(x for x in (flag, leg.note) if x)
        picks += mine

    picks.sort(key=lambda l: (-l.prob, l.player))
    shown = picks[:model.SCAN_TOP]
    # golden picks are always listed if they're playing, even below the cut
    for l in picks[model.SCAN_TOP:]:
        if l.golden.startswith("*"):
            shown.append(l)
    # list by game in tip-off order, strongest legs first within a game
    try:
        order = nba_data.tip_times(slate_date)
        tips = {g: t.strftime("%I:%M %p").lstrip("0") for g, t in order.items()}
    except Exception:
        tips, order = {}, {}
    far = datetime.max.replace(tzinfo=ZoneInfo("America/New_York"))
    shown.sort(key=lambda l: (order.get(l.game, far), l.game, -l.prob, l.player))

    rows = [[i + 1, l.golden, l.player, f"{l.game} {tips.get(l.game, '')}".strip(), l.market, l.line_text, pct(l.prob), l.recent, l.prior,
             f"{model.odds_to_beat(l.prob):+d}", f"B2B {l.b2b_record}" if l.b2b else "", l.note]
            for i, l in enumerate(shown)]
    print(f"\n{slate_date}: {len(schedule) // 2} games, {len(roster)} available players, {len(picks)} candidate legs")
    print(f"Injury report: {stamp + ' ET' if stamp else 'NOT AVAILABLE - check it yourself'}, "
          f"{ruled_out} rotation player(s) Out/Doubtful dropped\n")
    print(table(rows, ["#", "GOLD", "PLAYER", "GAME", "MKT", "LINE", "MODEL", "L20", "PRIOR", "BET IF DK >=", "", "NOTES"]))
    print("\nBET IF DK >= : the worst price that still gives a Safety edge. -250 is fine if that says -300; -350 is not.")
    print("Questionable players are listed but can't be Safety. slate re-reads the newest report, so a late upgrade counts.")

    out = Path(args.file)
    if out.exists():
        old = pd.read_csv(out, dtype=str, comment="#", encoding="utf-8-sig").fillna("")
        if "odds" in old and (old["odds"].str.strip() != "").any():
            backup = ROOT / "data" / f"tonight_backup_{date.today().isoformat()}.csv"
            out.replace(backup)
            print(f"(your previous {out.name} had odds in it - moved to {backup.relative_to(ROOT)})")
    pd.DataFrame([{"game": f"{l.game} {tips.get(l.game, '')}".strip(), "player": l.player, "market": l.market, "line": "" if l.market == "DD" else l.line_text,
                   "odds": "", "beat_if": model.odds_to_beat(l.prob), "model": pct(l.prob), "side": ""}
                  for l in shown]).to_csv(out, index=False, encoding="utf-8-sig")
    print(f"\nWrote {out.name}. Fill in the 'odds' column (leave blank if DK doesn't offer it), then run slate.")


# --- check -------------------------------------------------------------------
def cmd_check(args):
    """Hit chance for legs you already picked - no odds needed. CSV: parlay,player,market,line[,side]."""
    slate_date = nba_data.parse_date(args.date)
    season = nba_data.season_for(slate_date)
    entries = pd.read_csv(args.file, dtype=str, comment="#", skipinitialspace=True, encoding="utf-8-sig").fillna("")
    entries.columns = [c.strip().lower() for c in entries.columns]
    schedule = nba_data.games_on(slate_date)
    stamp, inj = injuries.report(slate_date)
    print(f"\n{slate_date}  injury report: {stamp + ' ET' if stamp else 'NOT AVAILABLE'}")

    for parlay, group in entries.groupby("parlay", sort=False):
        rows, p_all, games = [], 1.0, {}
        for _, e in group.iterrows():
            try:
                market = model.norm_market(e["market"])
                line, side = model.parse_line(e.get("line", ""), e.get("side", ""), market)
                p = nba_data.find_player(e["player"])
                cur = nba_data.game_log(p["id"], season)
                last = nba_data.game_log(p["id"], nba_data.prev_season(season))
                older = nba_data.game_log(p["id"], nba_data.prev_season(nba_data.prev_season(season)))
                status, reason = injuries.status(inj, p["full_name"])
                leg = Leg(p["full_name"], market, e.get("line", "").strip() or "-", line, side, -110)
                leg.team = nba_data.current_team(cur) or "?"
                leg.game = schedule.get(leg.team, "")
                model.evaluate(leg, cur, last, slate_date, older, status)
            except Exception as ex:
                rows.append(["?", e["player"], "", e["market"], e.get("line", ""), "", "", "", "", f"ERROR: {ex}"])
                continue
            flags = []
            if not leg.game:
                flags.append("NOT PLAYING TONIGHT")
            if status and status != "Available":
                flags.append(f"{status}: {reason}")
            if market == "3PM":
                flags.append("threes")
            if leg.bench:
                flags.append(f"bench ({leg.avg_min:.0f} min)")
            if leg.b2b:
                flags.append(f"B2B {leg.b2b_record}" + ("" if leg.b2b_proven else " unproven"))
            if leg.note:
                flags.append(leg.note)
            if leg.game:
                games[leg.game] = games.get(leg.game, 0) + 1
            playing = leg.game and status not in model.INJURY_SKIP
            p_all *= leg.prob if playing else 0.0
            rows.append([pct(leg.prob), leg.player, leg.game, leg.market, leg.line_text, leg.recent, leg.prior,
                         f"{model.american(min(leg.prob, 0.99)):+d}", golden_label(load_history(), leg.player, market),
                         "; ".join(flags)])
        print(f"\n=== {parlay}  ({len(group)} legs) ===")
        print(table(rows, ["HIT%", "PLAYER", "GAME", "MKT", "LINE", "L20", "PRIOR", "FAIR", "HIST", "FLAGS"]))
        same = [f"{g} x{n}" for g, n in games.items() if n > 1]
        fair = f"{model.american(p_all):+d}" if 0 < p_all < 1 else "-"
        print(f"  all legs hit: {p_all:.1%}  (fair parlay price {fair}; DK must pay MORE than this to be worth it)")
        if same:
            print(f"  same-game legs: {', '.join(same)} - their outcomes are linked, so treat the % as rough")


# --- slate -------------------------------------------------------------------
def cmd_slate(args):
    slate_date = nba_data.parse_date(args.date)
    season = nba_data.season_for(slate_date)
    entries = pd.read_csv(args.file, dtype=str, comment="#", skipinitialspace=True, encoding="utf-8-sig").fillna("")
    entries.columns = [c.strip().lower() for c in entries.columns]
    no_odds = entries["odds"].str.strip() == ""
    if no_odds.any():
        print(f"  {no_odds.sum()} leg(s) without odds skipped", file=sys.stderr)
    entries = entries[~no_odds]
    schedule = nba_data.games_on(slate_date)
    history = load_history()
    stamp, inj = injuries.report(slate_date)
    print(f"  injury report: {stamp + ' ET' if stamp else 'NOT AVAILABLE - check it yourself'}", file=sys.stderr)

    legs, errors = [], []
    for _, e in entries.iterrows():
        if not e.get("player", "").strip():
            continue
        try:
            market = model.norm_market(e["market"])
            line, side = model.parse_line(e.get("line", ""), e.get("side", ""), market)
            p = nba_data.find_player(e["player"])
            cur = nba_data.game_log(p["id"], season)
            last = nba_data.game_log(p["id"], nba_data.prev_season(season))
            older = nba_data.game_log(p["id"], nba_data.prev_season(nba_data.prev_season(season)))
            leg = Leg(p["full_name"], market, e.get("line", "").strip() or "-", line, side, int(e["odds"]))
            leg.team = nba_data.current_team(cur) or nba_data.current_team(last) or "?"
            leg.game = schedule.get(leg.team, "")
            status, reason = injuries.status(inj, p["full_name"])
            model.evaluate(leg, cur, last, slate_date, older, status)
            if status and status != "Available":
                leg.note = "; ".join(x for x in (f"{status}: {reason}", leg.note) if x)
            if not leg.game:
                leg.note = (leg.note + "; " if leg.note else "") + f"{leg.team} not on {slate_date} slate"
                leg.tag = "Skip"
            leg.golden = golden_label(history, leg.player, market)
            legs.append(leg)
            print(f"  ok  {leg.player} {market}", file=sys.stderr)
        except Exception as ex:  # keep going; one typo shouldn't kill the night
            errors.append(f"{e.get('player')} {e.get('market')}: {ex}")

    legs.sort(key=lambda l: ({"Safety": 0, "Crazy": 1, "Skip": 2}[l.tag], -l.edge))
    rows = [[l.tag, l.golden, l.player, l.game, l.market, ("u" if l.side == "under" else "") + l.line_text,
             f"{l.odds:+d}", l.recent, l.prior, pct(l.prob), pct(l.be), f"{l.edge:+.1%}",
             f"{l.b2b_record} {l.b2b_adj:+.0%}" if l.b2b else "", f"{l.avg_min:.0f}", "; ".join(x for x in (l.why, l.note) if x)] for l in legs]
    print(f"\n{slate_date}  ({len(legs)} legs)\n")
    print(table(rows, ["TAG", "GOLD", "PLAYER", "GAME", "MKT", "LINE", "ODDS", "L20", "PRIOR",
                       "MODEL", "B/E", "EDGE", "B2B", "MIN", "NOTES"]))

    slip = model.safety_slip(legs)
    print("\nSAFETY SLIP")
    if len(slip) < 3:
        print(f"  Only {len(slip)} Safety leg(s) in different games tonight. No slip - that's the model working.")
    else:
        p_all, dec = 1.0, 1.0
        for l in slip:
            p_all *= l.prob
            dec *= model.decimal_odds(l.odds)
            print(f"  {l.player:24} {l.market} {l.line_text:6} {l.odds:+d}   model {pct(l.prob)}  edge {l.edge:+.1%}")
        american = round((dec - 1) * 100) if dec >= 2 else round(-100 / (dec - 1))
        print(f"  hits {pct(p_all)} | est. parlay {american:+d} (b/e {pct(1 / dec)}) | EV per $1: {p_all * dec - 1:+.2f}")
        print("  (DK may price the slip differently - check their number against the b/e above)")

    if errors:
        print("\nSKIPPED:\n  " + "\n  ".join(errors))

    log = read_log()
    in_slip = {id(l) for l in slip}
    new = pd.DataFrame([{
        "date": slate_date.isoformat(), "player": l.player, "team": l.team, "game": l.game, "market": l.market,
        "line": l.line_text, "side": l.side, "odds": l.odds, "prob": round(l.prob, 4), "break_even": round(l.be, 4),
        "edge": round(l.edge, 4), "tag": l.tag, "why": l.why, "golden": l.golden, "b2b": l.b2b_record if l.b2b else "",
        "bench": int(l.bench), "in_slip": int(id(l) in in_slip), "bet": "", "close_odds": "", "actual": "",
        "result": ""} for l in legs], columns=LOG_COLS)
    # re-running the same night replaces that night's rows for the same legs, keeping your bet/close_odds notes
    key = ["date", "player", "market", "line", "side"]
    if not log.empty and not new.empty:
        old = log.set_index(key)
        for col in ("bet", "close_odds"):
            new[col] = [old[col].get(tuple(r), "") if tuple(r) in old.index else "" for r in new[key].astype(str).values]
        log = log[~log[key].astype(str).apply(tuple, axis=1).isin(set(new[key].astype(str).apply(tuple, axis=1)))]
    pd.concat([log, new], ignore_index=True).to_csv(LOG, index=False, encoding="utf-8-sig")
    print(f"\nLogged {len(new)} legs to {LOG.relative_to(ROOT)}. Mark the ones you bet with Y in the 'bet' column.")


# --- settle ------------------------------------------------------------------
def cmd_settle(args):
    upto = nba_data.parse_date(args.date) if args.date else date.today()
    log = read_log()
    todo = log[(log["result"] == "") & (log["date"] < upto.isoformat())]
    if todo.empty:
        print("Nothing to settle.")
        return
    logs = {}
    for i, r in todo.iterrows():
        d = nba_data.parse_date(r["date"])
        try:
            pid = nba_data.find_player(r["player"])["id"]
            k = (pid, nba_data.season_for(d))
            if k not in logs:
                logs[k] = nba_data.game_log(pid, k[1], fresh=True)
            gl = logs[k]
            game = gl[gl["date"] == d] if not gl.empty else gl
            if game.empty:
                log.at[i, "result"] = "VOID"   # DNP / game postponed
                continue
            line, side = model.parse_line(r["line"] if r["line"] != "-" else "", r["side"], r["market"])
            v = model.stat_value(game.iloc[0], r["market"])
            log.at[i, "actual"] = str(int(v))
            log.at[i, "result"] = model.grade(v, line, side)
        except Exception as ex:
            print(f"  could not settle {r['player']} {r['market']} {r['date']}: {ex}")
    log.to_csv(LOG, index=False, encoding="utf-8-sig")
    done = log.loc[todo.index]
    print(table([[r["date"], r["tag"], r["player"], r["market"], r["line"], r["actual"], r["result"]]
                 for _, r in done.iterrows()], ["DATE", "TAG", "PLAYER", "MKT", "LINE", "ACTUAL", "RESULT"]))


# --- report ------------------------------------------------------------------
def units(df: pd.DataFrame) -> float:
    return sum(model.decimal_odds(int(o)) - 1 if res == "HIT" else -1.0 for o, res in zip(df["odds"], df["result"]))


def summary_row(name: str, df: pd.DataFrame) -> list:
    if df.empty:
        return [name, 0, "-", "-", "-", "-"]
    return [name, len(df), pct((df["result"] == "HIT").mean()), pct(df["prob"].mean()),
            pct(df["break_even"].mean()), f"{units(df):+.1f}u"]


def cmd_report(args):
    log = read_log()
    s = log[log["result"].isin(["HIT", "MISS"])].copy()
    if s.empty:
        print("No settled legs yet.")
        return
    s["prob"] = s["prob"].astype(float)
    s["break_even"] = s["break_even"].astype(float)
    s["y"] = (s["result"] == "HIT").astype(int)
    days = s["date"].nunique()
    print(f"\n{len(s)} settled legs over {days} night(s)\n")

    print("CALIBRATION  (when the model says X%, does it hit X%?)")
    bins = [0, .5, .6, .7, .8, .9, 1.01]
    s["bucket"] = pd.cut(s["prob"], bins, right=False, labels=["<50", "50-60", "60-70", "70-80", "80-90", "90+"])
    rows = [[b, len(g), pct(g["prob"].mean()), pct(g["y"].mean())]
            for b, g in s.groupby("bucket", observed=True)]
    print(table(rows, ["MODEL SAYS", "LEGS", "AVG MODEL", "ACTUAL"]))

    model_brier = ((s["prob"] - s["y"]) ** 2).mean()
    book_brier = ((s["break_even"] - s["y"]) ** 2).mean()
    print(f"\nMODEL vs DRAFTKINGS  (Brier score, lower is better)")
    print(f"  model {model_brier:.4f}   DK implied {book_brier:.4f}   "
          f"-> {'model is sharper' if model_brier < book_brier else 'DK is sharper'} on these {len(s)} legs")
    print("  (DK implied includes the vig, so it is a slightly generous bar for the model)")

    print("\nBY TAG  (flat 1 unit on every leg, bet or not)")
    rows = [summary_row(t, s[s["tag"] == t]) for t in ("Safety", "Crazy", "Skip")]
    rows.append(summary_row("Golden *", s[s["golden"].str.startswith("*")]))
    rows.append(summary_row("Actually bet", s[s["bet"].str.upper().str.startswith("Y")]))
    print(table(rows, ["GROUP", "LEGS", "HIT", "MODEL", "B/E", "UNITS"]))

    safety = s[s["tag"] == "Safety"]
    print(f"\nVERDICT CHECK: {len(safety)}/100 Safety legs settled.", end=" ")
    if len(safety) >= 100:
        beat = safety["y"].mean() > safety["break_even"].mean()
        print("Safety legs " + ("BEAT" if beat else "DID NOT beat") + " their break-even odds.")
    else:
        print("Too early to call.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("tips", help="tonight's tip-off times as JSON")
    p.add_argument("--date")
    p.add_argument("--lead", type=int, default=60, help="minutes before first tip to run (default 60)")
    p = sub.add_parser("due", help="hourly gate for the scheduled task: DUE / NOT_DUE / ERROR")
    p.add_argument("--lead", type=int, default=90, help="open the window this many minutes before first tip")
    p = sub.add_parser("scan", help="find tonight's best legs to price on DK")
    p.add_argument("--file", default=str(ROOT / "tonight.csv"))
    p.add_argument("--date")
    p = sub.add_parser("check", help="hit chance for your own parlays, no odds needed")
    p.add_argument("--file", default=str(ROOT / "parlays.csv"))
    p.add_argument("--date")
    p = sub.add_parser("slate", help="score tonight's legs")
    p.add_argument("--file", default=str(ROOT / "tonight.csv"))
    p.add_argument("--date")
    p = sub.add_parser("settle", help="grade logged legs from box scores")
    p.add_argument("--date", help="settle legs before this date (default: today)")
    sub.add_parser("report", help="calibration and edge check")
    args = ap.parse_args()
    sys.stdout.reconfigure(errors="replace")   # accented names on a non-UTF-8 console
    {"tips": cmd_tips, "due": cmd_due, "scan": cmd_scan, "check": cmd_check, "slate": cmd_slate, "settle": cmd_settle, "report": cmd_report}[args.cmd](args)


if __name__ == "__main__":
    main()
