# Prop Commander: what we tested, what we found, and why the model was retired

**Period:** 2026-07-28 to 2026-08-05
**Scope:** independent audit of the projection model and the operational pipeline, followed by
repair work and a prospective evaluation programme.
**Outcome:** the model has no measurable edge over the market. Paid capture stopped; the
evaluation harness kept.

---

## Executive summary

Prop Commander projects WNBA player-prop outcomes and compares them to sportsbook prices. The
question the whole system exists to answer is whether its projections know anything the market
does not.

They do not. Fit a logistic model of the outcome on both the market's price and the model's
probability, and ask what the model's coefficient is once the price is already in the equation.
It is indistinguishable from zero. Adding the model's probability to the market's makes
out-of-sample predictions **worse**, not better.

This was measured on two different row selections, and the conclusion is the same on both:

| Universe | n / dates | market coef | model coef | model 95% CI |
| --- | --- | --- | --- | --- |
| Frozen decision records | 513 / 6 | +0.445 | +0.137 | [-0.187, +0.546] |
| Broader stored projections | 1,010 / 13 | +1.129 | +0.055 | [-0.139, +0.359] |

The first row is the stricter set — only props with an immutable `prediction_decisions` row, one
per player-market-game — and it is the one independently reproduced with a converged BFGS solve
and a 2,000-draw date bootstrap. The second comes from a wider selection using stored projections
and is reported as supporting evidence, not as the primary result.

The market coefficient differing between the two (0.445 versus 1.129) is itself informative. A
well-calibrated market should sit near 1.0. On the smaller, more recent set it does not, which is
the same small-sample instability that made the market look worse than a coin flip on the 4-date
prospective sample. It is a reason to distrust precision at this scale, not a reason to doubt the
direction: **on both selections the model's coefficient is small and its interval contains zero.**

That result is not a near miss to be closed with tuning. Every route to closing it was tested
and every one is shut:

| Hypothesis | Result |
| --- | --- |
| The probabilities are miscalibrated | True, and fixing it is not enough: recalibration recovers ~2/3 of the gap and still loses |
| The projected mean is biased | Recentring hurts; the gap is distribution skew, not bias |
| Minutes are the binding constraint | False. Minutes are 15.5% of error variance; the minutes model already ties a 10-game trailing average |
| Better rate modelling will do it | Rate is 80.7% of variance, but it is mostly shooting noise nobody forecasts |
| There is a profitable niche | 63 subgroups tested, zero survivors |
| Line movement is exploitable | No; directional agreement CI [0.365, 0.617] |
| Cross-book dispersion is exploitable | No; dispersion negligible across the 3 quoting books |
| Absence information is an edge | Suggestive on 4 dates (-0.0308), does not replicate on the larger sample (+0.0030) |

The structural reason is worth stating plainly. The market's own Brier score is 0.2464 against a
coin flip's 0.2500. **The total predictable signal in these markets is roughly 1.6%, and the
market already holds essentially all of it.** Books set the line at the median precisely so that
the bet is close to a coin flip. Profit at -110 requires 52.4% accuracy; the model achieves 52.3%
on its own selections.

More data cannot change this. The problem is not sample size — it is that public box scores
contain no information the price has not already absorbed.

---

## What was actually built

The audit's most useful product was not a model improvement. It was an evaluation harness
rigorous enough to *falsify* the model rather than argue about it.

- **Temporal integrity.** Features are computed as-of a cutoff strictly before tip. Verified: no
  sample could see post-tip information.
- **Immutable decisions.** A prediction is frozen at capture time with its probability, the
  market's no-vig probability, and the full context snapshot. It cannot be revised after the
  outcome is known.
- **Prospective vs retrospective separation.** Evidence is categorised, and retrospective
  evidence is permanently barred from activating a model.
- **Cluster-primary selection**, frozen at grading, so one offer per player-market-game is scored
  and bookmaker duplication cannot inflate a result.
- **Automatic grading** and calibration measurement.
- **Activation gates that bind and refuse**: sample count, independent game dates, MAE and Brier
  thresholds, no log-loss or minutes regression, no market-family regression, walk-forward
  validation, date-bootstrap intervals.

That harness is why the conclusions in this document are trustworthy. It cost real work and it
still runs at zero marginal cost.

---

## The evaluation programme

The plan was to collect 200 learning-eligible cluster-primary samples across 20 independent game
dates, then compare shadow models against production on evidence gathered *before* the fact.

It ran, and it produced 359 graded prospective samples across 14 games and 6 dates. Two things
about it are worth recording.

**The stopping rule was underpowered.** At 20 dates the 80%-power minimum detectable effect is
0.0086–0.0116 Brier. An economically meaningful edge is about 0.0035. Detecting *that* requires
122–219 dates. Had the programme run to completion and reported "no significant difference," the
result would have been uninformative in exactly the way a 4-date sample is.

**The sample count overstated independence by an order of magnitude.** 364 rows were 147
player-games from 14 games. Up to three props share a single player-game and therefore a single
minutes outcome; a whole slate shares one information environment. The counter now reports
player-games and games alongside the row count.

---

## Defects found and fixed

The audit surfaced a series of failures that had been invisible because they were silent. They
are listed here because the pattern matters more than any individual bug: **every one of them
looked healthy from the outside.**

### Data integrity

- **Player identity was duplicated 2:1.** 500 player rows collapsed to 223; one name held 41 rows.
  Only one row per name carried game logs, so projections worked via a name fallback while
  anything keyed on the prop's own player id silently found nothing. This is why the absence
  adjustment had never once fired on live data.
- **A zero-valued edge was demoted to missing.** `float(x or -1.0)` treated a genuine 0.0 edge as
  absent, silently distorting cluster-primary selection.
- **Grading had been dead for nine days.** It only ran from the API scheduler, which requires the
  dev server. Captures ran unattended; the server did not. Every credit spent in that window
  bought samples that would never be scored.

### The unattended capture crash

Ten paid captures spent 40 credits in one afternoon and wrote nothing. Each paid the vendor, then
died partway through the first prop, then hung in `status='running'` forever, so the next tick
saw the game as un-bought and bought it again. One game was purchased seven times.

Root cause: `connect()` returned a SQLite connection nobody closed, and refcounting cannot
reclaim one — `sqlite3.Connection` holds its prepared-statement cache in a reference cycle with
itself. Only the garbage collector could close those files, so descriptors accumulated at exactly
1.00 per call. A single game's ingest makes ~5,600 such calls and peaks near 400 live
connections. launchd allows 256 descriptors; an interactive shell allows 1,048,576. That 4096x
gap is why 350 tests and every manual run were blind to it.

The fix is a `Connection` subclass whose `__exit__` commits via `super()` and *then* closes.
Order is load-bearing: `close()` alone discards the open transaction, and the codebase has 269
`with connect()` blocks against ~5 explicit commits — closing first would have silently dropped
nearly every write in the application.

Four further defects would have re-armed it: the failure handler needed a database connection to
record the failure; the "already captured" guard read an artifact written *after* the crash point
while payment happened before it; the board unioned only one sync type, so per-game captures
discarded each other; and the daily credit ceiling reset on UTC midnight — 19:00 local — allowing
two full allowances per real day.

### Silent data-source failures

- **The injury feed returned a client-rendered shell for six weeks** and parsed to nothing. Nobody
  noticed. Replaced with ESPN's JSON API, and made to fail loudly.
- **ESPN began returning 403 to any request carrying a User-Agent header.** Measured three times
  each way: header set → 403, no header → 200. Two modules were affected a day apart; the second
  was missed because the header was set on the request rather than on the client.
- **Absences never ended.** Nothing expired an `out` flag, so it was permanent — five of
  thirty-eight flagged players had already returned. A phantom absence inflates every teammate's
  projected minutes, which is the exact error the absence model exists to remove, applied
  backwards. A player dropping off the injury report is now treated as the return signal.
- **A free quota probe was mistaken for real ingest, twice.** First it became "the board" and
  emptied the dashboard; later it reset the board's union every 30 minutes so three captures
  rendered as one. Non-ingesting run types are now enumerated in one place.
- **One unreachable host killed the entire free routine**, including grading, which needs no
  network at all. Steps are now independent.

### Evidence contamination

Production's probability pipeline changed mid-programme without a `model_version` bump, so 26 of
176 graded samples — a whole date — were produced by materially different code than the other
150, all labelled identically. The headline Brier for that sample was an average of two different
models. This is recorded as a caution: **binding the version string to the code that produces the
probability is a prerequisite for any future evaluation programme.**

---

## Things we were wrong about

Recording these matters as much as recording the findings.

1. **"Minutes are the binding constraint."** Asserted early and used to steer the roadmap. The
   variance decomposition says minutes are 15.5% of projection error and rate is 80.7%. Perfect
   minutes removes 19% of error variance. Worse, the minutes model (MAE 3.481) is statistically
   indistinguishable from a 10-game trailing average (3.471) — there is no edge there to build on.

2. **"The model improved to Brier 0.2498."** That figure averaged pre- and post-pipeline-change
   samples. The apparent improvement was largely the sample switching to different code.

3. **"Availability was unaffected by the ESPN fix."** It was dark for a full day. The check
   examined the HTTP client constructor and missed the header on the request itself.

4. **An apparent capture-distance effect was called "refuted."** Adversarial review found the
   honest description is "attenuated and non-significant" — the negative control reduces the
   effect by 40%, it does not eliminate it. The comparison is unanswerable either way, because
   capture distance is a game-level constant perfectly nested inside slate date.

5. **A shadow-model ranking looked meaningful.** Under multiplicity it is not: the best of seven
   shadows beats production in 16 of 16 null sign-flip patterns, with a median null margin three
   times *larger* than the observed one. "The best of seven wins" was a guaranteed output of the
   selection procedure.

---

## Capture programme, as it stands

- **Paid capture: stopped.** The LaunchAgent is removed, not merely unloaded.
- **Free daily routine: running.** Box scores, availability, a free event index, ESPN game context
  (spread and total, saving ~12 credits a day), and grading. Zero cost.
- **Data retained:** 6,061 graded outcomes, 359 graded prospective samples across 14 games.
- **Credits preserved:** 432.

---

## What would justify restarting

Not a better model. An information advantage.

Beating a market requires knowing something the price does not reflect. Nothing in this system
has that: it consumes public box scores, which are the same inputs the books use, several hours
later. A better fit to those inputs cannot produce an edge that the inputs do not contain.

If a genuine latency or information advantage ever exists — a source that knows a lineup or an
absence before the books adjust — the harness is already built to test whether it is worth money,
and testing it costs almost nothing. That is a sourcing question, not an engineering one.

Absent that, this project is complete and correctly answered.

---

## Appendix: key measurements

Measurements marked **(reproduced)** were re-derived independently from the database with a
converged solver, separately from the analysis that first produced them. The rest are single-source
and should be read as such.

| Measurement | Value | Sample |
| --- | --- | --- |
| Market Brier (no-vig) | 0.2506 **(reproduced)** / 0.2464 | 513 / 6 dates; 1,010 / 13 dates |
| Production model Brier | 0.2559 **(reproduced)** / 0.2556 | 513 / 6 dates; 1,010 / 13 dates |
| Coin-flip baseline | 0.2500 | — |
| Model coefficient given market | +0.137, CI [-0.187, +0.546] **(reproduced)** | 513 rows / 6 dates |
| Model coefficient given market | +0.055, CI [-0.139, +0.359] | 1,010 rows / 13 dates |
| Out-of-sample Brier, market alone | 0.2468 | leave-one-slate-out |
| Out-of-sample Brier, market + model | 0.2472 (worse) | leave-one-slate-out |
| Error variance: rate / minutes / cov | 0.807 / 0.155 / 0.038 | 1,010 rows |
| Minutes MAE, model vs trailing-10 | 3.481 vs 3.471 | 266 player-games |
| Minutes MAE needed for market parity | 2.414 (a 30% reduction) | oracle simulation |
| Optimal probability shrink toward 0.5 | 0.29 | retrospective |
| Recalibrated model vs market | still +0.0000 to +0.0043 worse | leave-one-slate-out |
| Subgroups tested / surviving | 63 / 0 | — |
| Breakeven accuracy at -110 | 52.4% | — |
| Model accuracy on its own picks | 52.3% | — |

Confidence intervals are date-bootstrapped, because samples within a slate are not independent.
Where a sample is small enough that the interval is uninformative, that is stated rather than
suppressed.

---

## Reproducing the primary result

The decisive figure — the model's coefficient once the market price is already in the equation —
is reproducible from the database with the row selection below. One row per
(game, player, prop type, line); pushes excluded; slate date shifted five hours so a late tip does
not land on the next UTC day.

The extracted data and a self-contained script are committed alongside this document, so the
central result can be checked without the database:

```bash
python docs/evidence/reproduce_findings.py
```

`docs/evidence/frozen_decisions.csv` is the 513-row primary set;
`prospective_t60_primaries.csv` is the 359-row prospective cohort. The query that produced them:

```sql
SELECT d.probability_more, d.market_probability_more, o.actual_value, s.line_value,
       date(g.commence_time,'-5 hours') AS slate
FROM prediction_decisions d
JOIN player_prop_snapshots s ON s.id = d.prop_snapshot_id
JOIN outcomes o             ON o.prop_snapshot_id = s.id
JOIN games g                ON g.id = s.game_id
WHERE d.probability_more IS NOT NULL
  AND d.market_probability_more IS NOT NULL
  AND o.actual_value IS NOT NULL
  AND s.source = 'the_odds_api'
GROUP BY s.game_id, s.player_id, s.prop_type, s.line_value;
```

The `GROUP BY` is load-bearing and was missing from the first published version of this query,
which returned 1,239 rows instead of 513 — the same prop quoted by several bookmakers counted
several times. Excluding pushes drops zero further rows on this dataset.

Fit `outcome ~ logit(market) + logit(model)` and bootstrap by slate date, not by row — props
within a slate share an information environment and props within a player-game share a single
minutes outcome, so row-level intervals are far too narrow.

A note on discipline, since it applies to everything above. Two claims in earlier drafts of this
document did not survive being checked: an apparent capture-distance effect that was confounded
beyond recovery, and a shadow-model ranking that dissolved under multiplicity. A third — that a
credential had leaked — was wrong on inspection of the value's actual structure. Every number here
that carries decision weight should be re-derived before it is relied on, including by whoever
wrote it down.
