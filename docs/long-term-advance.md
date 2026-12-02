# Long-term Advance

## Playable chapter opening (LTA 04, #297)

New Narrative advances record LTA/4. The last budgeted Narrative request
writes the opening scene, six proposed actions and `chapter_title`. It receives
the accepted world, actual clock, current location and cast, POV-filtered
history and Knowledge. The player input is empty. Delegation ends with the
simulated interval. Choosing a card fills the ordinary composer, and submitting
it starts an ordinary turn. New jobs validate all six distinct, POV-accessible
actions before publishing a chapter. A missing scene or incomplete menu keeps
the arrival checkpoint available for an explicit retry. Historical variants
retain their original menus. A missing or invalid title displays «Новая глава».

The first playable scene after a completed interval opens chapter II. The
number belongs to the branch snapshot. A decision shows its actual stop date
and keeps the current chapter. At the destination, «Завершить переход» resumes the outstanding stages.
«Повторить генерацию сцены» authorizes one arrival attempt after a scene error. A failed arrival,
missing menu or calendar-only advance retains its final job checkpoint. A
scene-only retry writes a sibling variant of the same turn from that checkpoint
and uses the recorded arrival prompt when present. Its request count includes
the previous attempts. «Ещё вариант» regenerates the advance from its recorded
starting context. «Откатить весь переход» archives the selected execution’s
segments and any intervening decision turns together. Normal single-turn
rollback remains available. The SQLite schema is unchanged. Recorded LTA/1–3
jobs regenerate under their original contract.

After «Начать главу», the ruler travels to the actual date, pauses, dissolves
and gives way to the chapter title and then the scene. The timeline samples
Runtime Calendar with a bounded number of divisions. Up to three markers
come from the player-visible chronicle. The projection works with configured
months, weekdays and undated relative clocks. In LTA/4 a week has the length
of the configured weekday cycle. New chapters can be replayed from the
chronicle in History. Animation, replay, title fallback and report viewing
make zero provider calls. Escape or «Пропустить» opens the scene immediately.
The «Плавные анимации» setting and system reduced-motion preference also apply.

### Period wishes

«Желаемое развитие» prioritizes a possible direction. «Заданный сюжет» gives
the author key events to develop within the selected autonomy, consent, risk
policy and explicit limits. When the hero must decide personally, the usual
decision boundary applies. A dated obligation keeps priority in either mode.

The planner keeps each sentence or line of the player's wishes with the
selected branch. Named characters use the same aliases and inflections as
Narrative context retrieval. Both hero and NPC periods can work on a wish.
Unfinished wishes remain eligible in later periods and after continuation.
The existing period Extraction associates developments with specific wishes.
Runtime checks its references against the accepted relationship, residence,
role or scene step before recording progress. A visit alone cannot confirm
a move. A shared household requires active residences at the same location
for the named residents. A refusal can explain an obstacle when the POV witnessed it.
The chronicle and opening scene project accepted evidence through Knowledge.
New authored periods focus on one line and retain earlier confirmed developments
available to their viewpoint. Lines sharing participants keep player order across continuations. A confirmed
obstacle or an explicit limit can release the next line. The existing author request can supply typed verification
targets alongside the scene. Runtime compares these with accepted records even
if Extraction drops the optional outcome annotation. Missing assent, a household
member without an active home, or an unplayed decision cannot be filled by prose.

One targeted Extraction repair per selected period may use remaining budget.
It receives the original scene and validation diagnostics. A replacement must
preserve independent accepted changes. After two periods without confirmed
progress for a line, a resumable stop preserves the reached date. A transport
failure stops at the last committed period. An explicit extension starts at
that boundary. Authored mode and hero autonomy are separate settings. In
natural mode the existing family decision boundary includes a new partner.

The preview waits for a 300 ms pause in edits and keeps the last result
while updating. Submission requires the preview for the current request and
save revision.

### Processing and recovery

The existing job SSE stream sends ordered public snapshots. Accepted calendar
minutes and visible counts are written with each period checkpoint. The client
subscribes again on reload. Periods can split at a newly due event, so the
display uses calendar progress and the current period number. A completed
calendar can still have an outstanding scene. The local elapsed-time display
does not drive backend stages. The public counts come from the same
Knowledge-filtered projection as the chronicle.

The automatic allocation includes two calls per estimated period, one arrival,
an applicable phone stage and a bounded allowance for wish repairs. A smaller
explicit cap can buy partial periods. It never expands automatically. On a
saved partial interval the recovery card shows the actual date, stop reason,
next operation and cap. An interrupted period and a failed arrival have
different resume paths. The branch is locked against ordinary turns until
completion, except at a player decision. Stopping an active job keeps its
private checkpoints until retry or abandonment. Whole-transition rollback
archives its published segments. No schema migration is needed.

The chapter ruler integrates a smooth rise to peak velocity over the first
quarter of its 6.5-second travel, holds that speed through the second quarter,
and decelerates over the remaining half. The endpoint holds for one second.
Directional blur affects the clipped ruler, and the particle playback rate
follows its speed. The full sequence takes 12.4 seconds.

### Reproduce the acceptance run

With the project’s Python environment active and frontend dependencies and
Playwright Chromium installed, run from the repository root:

```sh
python -m pytest -q tests/test_advance_wishes.py tests/test_chapter_opening.py tests/test_sequential_long_term.py tests/test_long_term_agency.py tests/test_long_term_advance.py tests/test_advance_chronicle.py
npm --prefix frontend run build
npm --prefix frontend run test:e2e -- advance-recovery.spec.ts advance-wishes.spec.ts chapter-transition.spec.ts long-term.spec.ts
```

The recovery suite seeds 10 July 2026 at 21:06 and authorizes two calls for a
three-year interval. It reloads while the local provider is gated, releases
the provider, inspects the saved stop, adds budget via the card, opens the
chapter on 10 July 2029 and plays the next turn. Both consent and the homes
of all three residents are checked in the backend regression. The anonymized
off-topic Extraction fixture is based on the supplied shift-closing example.
The subsequent malformed or corrective replies are test cases. A second test kills a worker
process just after SQLite commits the first period, runs the application's normal
startup recovery and checks the period IDs and provider ledger after retry.
The three-year simulation also runs under all twelve autonomy/event settings.
Restricted autonomy stops at the player's relationship decision.

In the supplied DeepSeek trace both wishes had four previous attempts and no
confirmed receipts. Their cast lists included the intended characters. The
effective instruction described the desired/open-ended mode and bundled both
lines with an unrelated opportunity. The scene described a shift closing; the
extracted character and thread updates supplied no partnership or housing
changes. That period gives no evidence that the Resolver rejected either
requested change. Earlier periods' Resolver diagnostics and the original UI
submission were unavailable. The invalid home location in the regression is
an independently reproducible rejection.

[Graphite processing and recovery](manual_qa/lta-04/recovery-graphite.webp) ·
[Parchment processing and recovery](manual_qa/lta-04/recovery-parchment.webp)

The browser suites use SQLite and the local scripted author in
`tests/e2e_server.py`. For a visible five-year transition, add
`--headed --project=desktop -g "5 years"` to the chapter suite. Setting
`LTA_RECORD=1` saves the full desktop sequence in the Playwright output
directory (requires Playwright FFmpeg). Both projects capture the real UI.
The mobile tests emulate Chromium viewports. The five-year mobile run also
samples animation frame intervals with fourfold CPU throttling.

[Recorded five-year transition (MP4)](manual_qa/lta-04/chapter.mp4) ·
[Graphite screenshots](manual_qa/lta-04/graphite.webp) ·
[Parchment screenshots](manual_qa/lta-04/parchment.webp)

## Period chronicle (LTA 03, #296)

After a published advance, the game opens «Что изменилось за это время».
Players can reopen the selected variant from the turn or from «Управление
игрой → Хронология → Хроники длительных переходов». Character comparisons
use the two historical cards, including the original crop, uploaded asset or
procedural descriptor. The timeline retains witnessed events and visible domain
transitions even when a later event restores the original value.

The final History packet stores the report in the same commit as the variant.
Older packets can be read from the active turn’s snapshots and the immutable
History interval. A continuation uses the first segment on that branch.
Reopening later checks the historical POV and current disclosure rules.
Loading this view makes no provider calls and writes no Knowledge. The SQLite
schema and recorded simulation contracts are unchanged.

## Hero autonomy (LTA 02, #295)

LTA 02 introduced contract 3. The request stores the autonomous
actor, event direction, wishes, free-text limits and excluded decision domains
alongside the original interval and History branch. The default is
`player_controlled`. An explicit `natural` grant permits ordinary development
and reserves irreversible choices for the player. A `full` grant also permits
long-term commitments. All modes retain the world's risk, consent and Knowledge
rules. A wish for a relationship does not establish the other person's response.

Hero periods share the existing call cap with NPC periods. On a hero period
Extraction classifies choices in the scene and checks the player's written
limits. The Resolver also checks the affected canonical records, existing phase
owners, significance and explicit domain exclusions. Starting a role is a
significant choice. Moving home, forming a family, permanently changing
appearance, replacing a career or changing values are irreversible choices in
natural mode. Employer closure is an external event subject to the risk policy.
A new voluntary partnership needs the other person's accepted response.

A decision stops the clock at the actual boundary. The player makes an ordinary
turn, then confirms continuation from that variant to the original date. The
continuation token belongs to the current History head. Retrying a worker uses
its existing private checkpoints. Regeneration replays the recorded request
against the original snapshot. None of these operations grants autonomy to the
next ordinary turn. Historical LTA/1 and LTA/2 jobs retain their contracts.
The optional request and report fields require no SQLite migration.

## Sequential periods (LTA 01, #294)

LTA 01 jobs recorded LTA contract 2 alongside the Extraction contract. The
request accepts weeks, months or years, a reason, an optional call ceiling
(0–64), and an event mode (`predictable`, `balanced`, `unpredictable`, or
`fateful`). The default is balanced. Pacing ranks eligible opportunities using
that direction, canonical ties and previous consideration. The same risk policy
and player-controlled agency apply in every mode.

The preview estimates a bounded number of shared periods from calendar months,
cast size, due processes and model context capacity. Each period uses the
existing background Narrative and Extraction/10–11 Resolver. Due dates and
accepted changes can introduce earlier boundaries. Later requests use the new
History head, profiles, roles, relationships and Knowledge. Independent valid
changes survive local rejection. A quiet period requires no invented outcome.

Known-date age updates use `life_period()` and `visual_age()` at LTA boundaries.
An automatic human descriptor changes stage and visual age on a category
crossing. Its seed, style and individual features persist. Manual ages, uploaded
assets and absent portraits keep their own presentation. Personality and values
use accepted experience, including evidence from distinct periods of one turn.

Each period writes a private History node and a revision- and attempt-fenced
checkpoint on the existing job. The save publishes the selected head atomically.
A worker retry starts at its checkpoint with the job's already-spent calls.
When a positive ceiling runs out, the player can authorize another bounded
job from the selected snapshot with its continuation ID. This retains the
original destination, direction and execution ID. An explicit zero runs the
calendar and objective processes. Phone activity and the player-facing arrival
use the same ceiling. A continuation at the destination can finish a pending
stage without replaying the intervening years. The historical variant owns its
own before/after snapshots and History head.

Tests: `tests/test_sequential_long_term.py`, `tests/test_long_term_advance.py`,
`tests/test_portrait_visual_age.py` and `frontend/e2e/long-term.spec.ts`.

## Recorded #43 contract

`long_term.plan` produces a disposable deterministic projection over canonical
v3 state and ContextScope. `long_term.run` resolves a bounded number of groups,
then publishes through the existing job/variant/History transaction. There is no
second runtime, scheduler, NPC agent, Knowledge store or daily simulation.

The request specifies weeks/months/years and a hard cap of 0–8 provider attempts.
One uncertain group uses at most two calls: Narrative and existing Extraction.
There is no automatic repair call. Groups contain at most three causes; new
identity proposals are capped at two and require an accepted role or relation.
Structured due and known-date age transitions execute independently of this cap.
A pregnancy becoming due is not a completed birth. Unsupported outcomes stay
unresolved and receive diagnostics. Cancellation does not publish partial state.

Ranking is stable: due cause/process priority, controlled involvement, current
ContextScope, established ties, dormancy and canonical ID tie breaking. Selected
groups run in chronological order. NPC relevance is derived, not life status;
canonical Characters are never deleted or recreated on dormancy/reactivation.
Pacing/risk continues to be owned by #68. Opportunity domains identify possible
work, education, contacts, relationships and moves; they are not completed events.
Player opportunities are returned for an explicit ordinary player decision.

Annual dates use first/last/count rather than expanding days or years. Gregorian
and custom profiles use #37 arithmetic. Detailed Time Skip remains unchanged.
Actual outcomes reuse #38/#39/#40/#41/#66/#67/#76 resolver/provenance rules.
Opportunity receipts are queried from the existing branch History DAG.

## Persistence and presentation

The dedicated endpoint creates a normal durable job with before/after snapshots,
revision checks and immutable variants. A provider attempt uses existing usage
instrumentation. Regeneration preserves the original request and recorded
Narrative messages keyed by canonical candidate group (independent of skipped
Extraction calls). No SQL schema change or historical snapshot rewrite is used.
Optional result metadata lives in the snapshot and History report.

The shared responsive dialog previews the date and interruption before starting.
Results distinguish player decisions and off-camera observer summaries. Observer
information never grants Character Knowledge. Event evidence and fact-level
knowledge transitions remain required; public-looking state is not broadcast.

## Acceptance coverage

Primary tests: `tests/test_long_term_advance.py`; existing owner tests continue
to validate their resolver contracts.

| Criterion | Implementation / automated coverage |
| --- | --- |
| 5/15 years without day loops | Interval adapter; `test_long_advance_no_calls_or_invented_biography` |
| Hard cap with 100+ NPC | `test_hard_cap_100_npcs_and_deterministic_transitions` (120 NPC, caps 0–8) |
| Deterministic transitions survive exhausted budget | Same test; `test_due_process_survives_zero_budget_without_invented_birth` |
| Unselected outcomes remain unresolved | Canonical sources unchanged; per-source report reasons |
| Stable ordering | Hypothesis mapping-order regression |
| Holidays/birthdays do not create scenes | Coalesced annual dates regression |
| Due commitment is pending; cancellations/rescheduling/dependencies | Commitment interruption and dependency tests |
| Pregnancy and birth use #41 | Accepted birth regression and existing reproduction suite |
| Invalid protagonist / incapacity | Accepted illness/death at a scheduled boundary enters #42; denied-risk, existing-death and incapacity regressions |
| Dormant identity/history retained | Derived relevance/reactivation regression |
| Personality needs canonical experience | Accepted course/turning-point regression; bounded Milestone source query/deduplication; zero-budget no-trait regression |
| Child growth without adult personality generation | Born child → 15-year advance regression |
| Education/work chronology | Accepted role and course completion regressions; existing residence/role suite |
| Contextual opportunities; no silent player acceptance | Role opportunity regression, bounded #68 selection and branch-specific receipt deduplication |
| Accepted outcomes carry provenance | Source-linked events, owner resolver tests |
| New characters require accepted continuing identity | Accepted friendship creates one minimal canonical identity; incidental/duplicate preparation regressions |
| Secret relocation / independent knowledge facets | Secret residence and work-message regressions |
| Significant remote communication | Read/answered evidence required; delivered-only message is not a response cause or knowledge broadcast |
| Extraction cannot advance the clock | Rejected nonzero elapsed time; deterministic target survives without repair calls |
| Told facts and suspected beliefs | Explicit message evidence, unchanged suspicion and JSON round-trip test |
| No global Knowledge broadcast / per-fact model loop | Group pipeline and 120-NPC hard-cap regression |
| Save/reload/rollback/branch/regenerate | Real job/variant regression on extended #78 world; replay after a changed number of Extraction calls |
| Ordinary Narrative and Time Skip | Existing full Python suite and ordinary follow-up smoke |
| Desktop/mobile | `frontend/e2e/long-term.spec.ts` in both configured projects |

Browser execution and complete final CI are required before merge. Deterministic
fakes validate Runtime semantics, not the literary quality of arbitrary providers.

## Historical bounds of the #43 contract

At most four uncertain groups can be resolved per request. Pending outcomes may
remain unresolved even after the target date. Player commitments stop progression
for an ordinary decision; off-camera groups cannot act for the controlled actor.
Risk-permitted death of an observed/uncontrolled protagonist uses the existing
consequence policy and stops at the accepted event. No aging-to-death rule exists.

Relevance is projected once per interval; dormant records remain canonical.
Registry traversal for deterministic projection is linear, while semantic calls
and new identity proposals are capped independently of registry size and interval.
Provider/transport failure retains the existing atomic failed-job behavior; it
does not publish a partial world. Exhausted semantic budget still advances certain
transitions. No live paid-provider validation is performed.
