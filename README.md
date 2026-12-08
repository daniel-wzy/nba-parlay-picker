# NBA Parlay Picker

Answers one question: **which of tonight's legs actually beat DraftKings' odds?**

> **Status: archived (Dec 2026).** No longer used or maintained. The scheduled automation is turned off. Kept as a portfolio project. Nothing here is betting advice.

## Setup

```
pip install -r requirements.txt
```

Data comes from stats.nba.com (via `nba_api`) and the league's official injury report PDF. No API keys needed. For golden picks, copy `data/history.example.csv` to `data/history.csv` and record your own wins and losses. For `check`, copy `parlays.example.csv` to `parlays.csv`.

## Nightly routine (~5 min)

1. `python picker.py scan` checks every player in tonight's games and lists ~30 legs (plus your golden picks), grouped by game in tip-off order, with the **worst DK price that's still worth it** (`BET IF DK >=`). For each player and stat it picks the milestone the model gives 65–82% (closest to 72%). Safer lines get priced at −500 to −1000+ by DK and have no value. It writes them to `tonight.csv` with the `odds` column blank.
2. Look those legs up on DK and type the price into `odds`. Leave it blank if DK doesn't offer that line. You can also change a line to the one DK actually has, or add your own rows.
3. `python picker.py slate` scores the priced legs, picks a 3-leg Safety slip, and logs **every** priced leg to `data/log.csv`.
4. Put `Y` in `bet` in `data/log.csv` for the legs you actually played. Optionally fill `close_odds` with the odds right before tip.
5. Next day: `python picker.py settle` grades yesterday's legs from box scores.
6. Any time: `python picker.py report` shows calibration, model vs DK, and results by tag.

## Automation (Claude scheduled task)

*Turned off since the project was archived.* The **NBA pregame picks** task (Scheduled section of the Claude app sidebar) fired every hour from 10 AM to 9 PM.

- Each run first does `python picker.py due`. On most runs that prints `NOT_DUE` and the run ends right away.
- On game days, the first run inside the window (first tip −90 min, up to the last tip) is `DUE`, usually 60–90 min before tip. That run settles earlier legs, runs `scan`, and sends a push notification with the top legs.
- Reply in that run's session with DK odds (`3: -250, 7: -400`) and it fills `tonight.csv`, runs `slate`, and gives you the slip.
- It runs once per day (marker file in `data/cache`). It needs the Claude app open; if the app was closed, a missed run fires on next launch, and still counts if a game hasn't started yet.

## Injuries

`scan` and `slate` both pull the newest **official NBA injury report** (the league's PDF, updated through the day) every time they run.

- **Out / Doubtful**: dropped from `scan`, always Skip in `slate`.
- **Questionable**: listed with the reason, but can't be Safety. Run `slate` closer to tip and a late upgrade to Probable/Available counts.
- **Probable / Available**: no effect.

If the report can't be fetched, both commands say `NOT AVAILABLE` and keep going. Check it yourself that night. Which statuses do what is set at the top of `model.py`.

## Checking your own parlays

Put your legs in `parlays.csv` (`parlay,player,market,line`) and run `python picker.py check`. No odds needed: it prints each leg's hit %, its fair price, injury/B2B/threes/bench flags, and each parlay's chance of all legs hitting.

## The model

- Hit rate vs tonight's line over the last 20 games, pulled toward last season's hit rate (worth 10 fake games).
- Back-to-back: his own hit rate on past 2nd nights (last 3 seasons) vs his rested games, pulled toward the league's −4 points. It can shrink the penalty to 0 but never turns it into a boost.
- Edge = model probability − DK break-even (vig included).

## Tags

| Tag | Rule |
|---|---|
| Safety | model ≥ 65%, edge ≥ +4 pts, and not threes, not a bench guy (<24 min avg last 10), and not on a back-to-back unless he's hit tonight's line in ≥70% of ≥6 past back-to-backs (`B2B_HARD_BLOCK = True` restores the old flat ban) |
| Crazy | plus money and edge ≥ +5 pts |
| Skip | everything else, including any player whose team isn't on tonight's slate |
| Golden `*` | your history (`data/history.csv`) shows ≥2 wins and 0 losses on that player + market. Info only: it never makes a leg Safety by itself. |

All knobs are at the top of `model.py`.

## When to decide on v2

After about 100 Safety legs (`report` counts them): if Safety legs don't beat their break-even, the model has no edge and more features won't fix it.
