# Long-term Advance

## Playable chapter opening (LTA 04, #297)

New Narrative advances record LTA/4. The arrival Narrative request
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
The recovery card shows the additional allowance for a scene attempt and its consistency check.
A client that authorizes only one call can resume the outstanding check from the saved draft. A failed arrival,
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

### Interval authoring and period wishes

New LTA/4 jobs pin the interval contract in their job configuration. Regeneration
of a recorded job and continuation of an earlier execution retain their original
contract. The private checkpoint belongs to one execution and active History branch.

The first scheduled Narrative request returns a provisional plan for the complete
horizon, plus the episodes lived in the current window. The Director selects
canonical context about ongoing threads, personalities, relationships, commitments
and settings. DeepSeek chooses the cast, initiatives, connections, turning points
and opportunities for player decisions. Each later author request receives the
current world, its provisional plan, unresolved wishes and recent accepted changes.
The author can revise the plan or pursue a new thread. Only episode prose enters
Extraction. A plan cannot create a Fact or grant Knowledge.

Episodes have offsets from the period start in world minutes or whole days, and
may cite earlier episodes as prerequisites. A single Extraction returns indexed
deltas for these episodes. Runtime applies them chronologically with the existing
StateResolver and stamps accepted consequences at their own dates. A newly
established deadline can shorten the window. A player decision stops execution.
A quiet period requires an explanation. Extraction reviews temporal coverage as
part of its usual request. If it identifies a single end scene standing in for
months, the job saves a recoverable review at the preceding confirmed date.

«Желаемое развитие» lets a line evolve toward a different outcome. «Заданный сюжет»
sets key developments within the selected authority, consent, risk and campaign
rules. Both modes carry outstanding wishes across periods. The author can specify
dependencies even when wishes mention different people. Natural autonomy permits
dating, an ordinary change of residence, education and ordinary career decisions.
Individual assent, explicit restrictions, and radical decisions retain their
respective checks. Delegation expires when the period ends.

The period author and Extraction can provide verification targets. Runtime checks
accepted relationship, home and role records independently of the optional
`wish_outcomes` annotations. Household verification checks the moving resident and
each named co-resident. A witnessed refusal or intermediate step can explain
progress. The chronicle distinguishes missing POV confirmation from an observed
alternative outcome. Old residence rows without a disclosed fact can limit the
public explanation. The job records rejected records with a period, episode and
Resolver diagnostic. An Extraction correction can spend at most one more call
in a period and must preserve independently accepted changes. After two attempted
periods without confirmed progress on an available line, the player can review
the partial result and authorize continuation.

The opening uses the same branch-bounded, Knowledge-filtered timeline as the
chronicle, including changes unrelated to wishes. For a dense interval the
context builder can sample across its dates to fit the model window. The new
chapter includes the final clock, camera and cast. A separately metered read-only
interpretation of the actual opening prose checks place, physical actors, time
and agency. A contradiction keeps the draft out of the playable history and
provides feedback for the next scene attempt. If the cap runs out after writing
the draft, continuation buys only its outstanding verification. A recovered
worker reuses the verification receipt when its exact input matches.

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

Automatic mode is the default. The preview estimates two calls per period and accounts
for known calendar boundaries, the opening, its read-only check, phone activity and wish repairs.
A new interval attempt can use up to 64 calls. The estimate and ceiling are shown before launch.
If new deadlines split periods or Extraction needs another pass, the same job can continue
past the estimate. It stops spending as soon as the chapter is ready. Explicit limits, including
zero, stay binding. Recorded jobs keep their original ceiling on worker retry and regeneration.

The recovery card shows the reached date and target time, the stop reason and the pending stage.
Clicking **Продолжить переход** starts an automatic continuation from the saved checkpoint.
A manual cap for the new attempt is available under **Настроить лимит вручную**.
When only chapter preparation remains, the server budgets just the outstanding final stages. An interrupted period and a failed arrival have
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
python -m pytest -q tests/test_lta_intervals.py tests/test_advance_wishes.py tests/test_chapter_opening.py tests/test_sequential_long_term.py tests/test_long_term_agency.py tests/test_long_term_advance.py tests/test_advance_chronicle.py
npm --prefix frontend run build
npm --prefix frontend run test:e2e -- advance-recovery.spec.ts advance-wishes.spec.ts chapter-transition.spec.ts long-term.spec.ts
```

The recovery suite seeds 10 July 2026 at 21:06 and authorizes two calls for a
three-year interval. It reloads while the local provider is gated, releases
the provider, inspects the saved stop, resumes with automatic or manual allocation, opens the
chapter on 10 July 2029 and plays the next turn. Both consent and the homes
of all three residents are checked in the backend regression. The anonymized
off-topic Extraction fixture is based on the supplied shift-closing example.
The subsequent malformed or corrective replies are test cases. A second test kills a worker
process just after SQLite commits the first period, runs the application's normal
startup recovery and checks the period IDs and provider ledger after retry.
The three-year simulation also runs under all twelve autonomy/event settings.
Restricted autonomy stops at the player's relationship decision.

In an earlier supplied DeepSeek trace both wishes had four previous attempts and no
confirmed receipts. Their cast lists included the intended characters. The
effective instruction described the desired/open-ended mode and bundled both
lines with an unrelated opportunity. The scene described a shift closing; the
extracted character and thread updates supplied no partnership or housing
changes. That period gives no evidence that the Resolver rejected either
requested change. Earlier periods' Resolver diagnostics and the original UI
submission were unavailable. The invalid home location in the regression is
an independently reproducible rejection. [Interval audit and diagnostic scenarios](lta-interval-audit.md)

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

### Interval output budgets and interrupted streams

Auto mode budgets the interval author's plan, wish criteria and dated prose together. Space for prose grows logarithmically with elapsed days. Active lines and unresolved wishes contribute to the plan allowance. These weights describe output space and impose no event counts. Extraction reserves space for the actual supplied prose and each requested episode's structured consequences. A single-episode repair uses that episode's material. The opening reserves the chosen scene detail plus six actions and a title. Its grounding check requests 512 tokens plus the model's effective reasoning reserve in auto mode. Optional phone activity retains its separate ceiling of 1,800 tokens. Chronicle and playback are deterministic. Every dispatched request still passes the provider input, output and context checks.

A confirmed Narrative length stop halves a multi-day period down to a one-day floor. One shorter author attempt can run in the current allocation if calls remain. Later periods use the new span. Extraction splits an oversized multi-episode output into ordered ranges. It receives the whole lived text for coverage and keeps the original episode numbers across ranges. Completed ranges and the validated author draft are private checkpoints. Reconnection, resume and restart keep the branch's accepted History. A partial JSON prefix cannot enter the world state. A job retry can consume a completed provider receipt saved just before worker loss if its stage, context key and messages match. A new variant cannot consume another job's receipt.

The recovery card and chronicle report the failed operation and distinguish provider length, timeout, transport interruption, incomplete text and invalid structure. Context diagnostics include the effective wire allowance, provider usage when received, terminal reason and sanitized stream metadata. A missing usage trailer gives unknown usage. The 60-second SDK timeout applies to an idle read. A stream can run longer while data or keepalives arrive.

### Period review and downloadable diagnostics

The recovery card and interim chronicle distinguish an interval represented by a single scene, an interval in which every episode failed validation, and two consecutive periods without evidence for an authored wish. In desired mode, an open wish after two such periods goes back to the author for a grounded next step or alternative. Other world activity can continue within the selected budget.

In **Диагностика → Контекст**, select **Ход** and **Запрос**, then **Скачать диагностику**. The browser saves a UTF-8 JSON file named from both displayed selections. It includes the selected request's recorded input and response, budget, usage, finish reason and provider diagnostics when available. For an LTA request it also includes the job's request sequence, saved periods, Resolver diagnostics and reason for stopping from that variant or its latest checkpoint. Earlier logs may lack these fields. The file can contain GM-only material from the selected context. Downloading it is local and makes no model call.

### Opening verification and career choices

The semantic reader receives the complete opening text, the canonical camera and time, the current place and its aliases, and the names of present, observed and viewpoint characters. A newly introduced physical participant or a conflicting location can be reported without an ID. The request size depends on the scene and its cast. Provider preflight still enforces the configured input, context and output limits. A draft too large to verify stays unpublished.

During an interval, Extraction marks an ordinary promotion, transfer or scheduled completion of studies with `significance=routine` when it closes or replaces a role. A radical voluntary change uses `major`. Under natural autonomy an unclassified voluntary closure or replacement is reserved for the player's decision. A separately attributed external dismissal follows the existing risk and agency rules. Ordinary new employment and education remain available.

### Full LTA attempt export

Select the LTA turn or one of its requests under **Диагностика → Контекст**, then choose **Скачать всю попытку LTA**. **Скачать диагностику** exports only the selected request. The full JSON covers the selected job, including worker retries, interrupted responses and optional final stages. An explicit continuation or regenerated variant has its own job and export. An attempt can have zero provider requests.

The file records request bodies and received responses in dispatch order, provider usage and finish reasons, the period report, and accepted History since this attempt's starting checkpoint. New interval requests also record per-episode Resolver checks under `diagnostics.episode_validations`; a repair can yield a different interpretation. Use the saved History to identify the consequences that reached canon. Older attempts expose the evidence actually saved at the time. Downloading reads a single SQLite snapshot without starting a job or contacting a provider. The file contains GM material, including hidden world facts. Transport credentials and raw job configurations are excluded.

### DeepSeek Thinking for one long-term advance

In **Длительный переход → Thinking длительного перехода**, select **Off**, **Low** or **High** for a supported DeepSeek model. A new advance defaults to Off independently of the narrator. The selection applies to the interval plan, Narrative, Extraction, repairs and chapter stages. Continuing a saved advance keeps its mode. To try another mode for the remaining periods, open the advance dialog, select **Продолжить к исходной дате** and change Thinking. Worker retries and regenerated variants retain their recorded mode. Older continuations without a recorded LTA mode default to Off.

The provider's output limit includes both reasoning and visible text. In automatic mode, the planner budgets visible interval JSON from the duration, active threads, wishes and episode data. For period Narrative and Extraction (including repair), Low reserves two reasoning tokens per planned visible token and High reserves three, subject to model and context limits. This is planning headroom. The provider determines actual usage. Manual output limits apply to the combined output. The call-count limit still applies across the attempt.

**Диагностика → Контекст** shows the effective mode, output allowance, planning reserve, actual output tokens and, when reported, the number of those output tokens used for reasoning. A length stop can occur with zero visible text. A full export retains the provider usage breakdown and finish reason.
