# Codex repository instructions

## Scope and source of truth
- These instructions apply to the entire repository.
- Read the relevant implementation and tests before changing behavior. README is orientation, not proof that a feature is already merged or complete.
- Follow the GitHub issue/PR acceptance criteria. If they conflict with these instructions, explain the conflict rather than silently overriding either.
- Keep changes focused; do not opportunistically rewrite unrelated modules.

## Automation and background runs

- Create automations, schedule tasks, set up periodic checks, or start background runs only with the user's explicit permission for that action.
- When the user asks for work after a future event, obtain separate explicit permission before setting up an automation or background check for that event.

## Incidental defects discovered during a task
- Stay alert for defects, architectural violations, and regression risks discovered while implementing the assigned task, including in adjacent services and modules.
- Fix defects directly related to the requested behavior or necessary for a correct implementation within the same PR. Small, obvious defects in code already being changed may also be fixed when the change is localized, low-risk, and does not expand the architectural scope.
- For unrelated P0/P1 defects threatening Runtime integrity, persistence, Knowledge, security, or user data, report the finding and its impact promptly. Do not expand the PR to fix them without explicit approval unless they directly block the assigned task.
- Do not independently fix unrelated defects, perform opportunistic refactors, rewrite modules, or change public contracts. Record out-of-scope findings in the final report with location, evidence, severity, impact, and recommended remediation.
- Distinguish confirmed defects from hypotheses. Do not weaken tests or validation to hide discovered problems.
- Keep the final report's out-of-scope findings separate from changes actually implemented.

## Architecture
- The application uses a FastAPI backend, SQLite persistence, and a React + TypeScript frontend built with Vite.
- Keep domain logic out of HTTP handlers and UI components. Preserve existing service, persistence, provider, and runtime boundaries; inspect actual module layout before choosing files.
- Narrative and Chat are separate playable modes. Narrative is the only canonical WorldState runtime: keep world generation, literary Extraction, Resolver and canonical persistence in their existing owners. Chat owns only text campaigns, message branches, approved memory and configuration versions; it must not write Narrative WorldState or run Extraction/Resolver. Never convert an existing save in place; an explicit Narrative → Chat action creates a separate snapshot-based campaign.
- Chat creation remains an author draft until explicit memory approval; the opening is one ordinary Chat request without a synthetic player action. Preserve automatic context capability provenance and require a manual limit when metadata is unknown.
- Prefer existing abstractions and established dependencies to new frameworks, parallel implementations, or speculative generalization.
- Do not implement future modes or features unless requested by the task.

## Product philosophy: DeepSeek leads, Runtime supports
- The primary product goal is a compelling, coherent, uninterrupted role-playing story over many turns. Judge changes by playability and narrative continuity, not merely by the number of Runtime validations passed.
- DeepSeek is the creative director and author: it develops plot, dialogue, NPC initiative, relationships, new characters, locations, and consequential events without requiring advance permission from Runtime for ordinary creative decisions.
- Runtime is DeepSeek's assistant, not its gatekeeper. It provides durable world memory, relevant canonical context, deterministic simulation and calculations (calendar, chronology, ages, pregnancy stages and due dates, lifecycle progression, and other objective processes), and reliable persistence of consequences.
- Extraction interprets what actually happened in completed Narrative; Runtime should derive technical links and bookkeeping deterministically wherever possible. Do not make the LLM reproduce redundant Event/Fact/Knowledge/Movement evidence or metadata merely to satisfy internal plumbing.
- Preserve meaningful invariants: explicit player agency and consent, character-specific Knowledge and secrets, established chronology, objective biological/lifecycle constraints, and canonical identity. Creative freedom is not permission to rewrite established history. A major date error (for example, describing an event from five days ago as yesterday) is a serious continuity defect.
- Treat minor ambiguity, harmless prose imprecision, and nonessential metadata mismatches as warnings or safely omitted changes, not reasons to stop a playable turn. Never silently commit a major contradiction, invent missing semantic facts, or sacrifice canonical consistency.
- Prefer targeted narrative correction for serious contradictions before presenting or committing them; avoid regenerating entire scenes or adding LLM calls for minor defects. Preserve atomicity for dependent changes, while allowing independent valid consequences to survive a recoverable error when safe.
- Runtime must not use brittle keyword/regex heuristics to adjudicate literary meaning, or impose increasingly redundant blocking validations. Semantic interpretation belongs to Extraction; deterministic validation and state updates belong to Runtime.
- When revising Extraction, favor a simpler semantic interface and deterministic compilation into existing domain records, retaining compatibility with current saves and Runtime invariants. Validate architectural changes against real saved Narrative/Extraction/Runtime QA evidence, including false positives, missed outcomes, cost, latency, and long-session playability.
- If an existing rule predominantly obstructs legitimate storytelling without protecting a substantial invariant, simplify or remove it with regression coverage rather than layering another workaround on top.

## Narrative invariants
- Canonical World State, not prose, is the authoritative persistent state.
- Preserve separation of POV (camera/perspective) and Controlled Actor (player agency). Observing an NPC or using “World without protagonist” must not silently transfer control.
- Do not let LLM-generated prose or extraction assign the controlled actor goals, intentions, Emotion, commitments, or decisions without evidence of explicit player input. Directed Relationship feelings may evolve autonomously only from accepted canonical interaction evidence with provenance and bounded changes (#107); explicit player overrides take priority. Narrative prose alone never proves feelings.
- Only an explicitly submitted LTA interval can delegate choices for its recorded controlled actor. Validate the original request, branch, dates, mode and explicit limits in the period Resolver. Wishes grant neither outcomes nor NPC consent. Stop before a choice outside the mode and use an ordinary player-authored turn to decide. Ordinary turns, canceled jobs and sibling variants cannot inherit period authority.
- On LTA/4, the shared final Narrative attempt opens the chapter from accepted POV canon with empty player input. Keep chapter metadata with its variant. A scene-only retry uses the terminal checkpoint, while regeneration retains the original before boundary. Chronicle playback and chapter numbering are deterministic.
- Respect character-specific knowledge and secrets. Do not leak omniscient information into a character's context.
- DeepSeek authors NPC actions and narrative outcomes; Extraction alone interprets literary meaning. Runtime validates structure, canonical dependencies, agency and Knowledge, never exact prose anchors or Director permits. `final_scene.present_character_ids` owns internal scene membership; Extraction/6 derives it from the ordered semantic scene and explicit non-derivable visibility, while recorded v1–v5 retain their original wire contract; neither absence nor observation alone changes known geography in new turns/background/LTA. Actual departure to an unknown destination uses Movement assertion=departure with a null endpoint and known origin; an optional source Event must not contradict it. Legacy ordinary producer records keep their recorded interpretation. Choices require actor-accessible sources; optional suggestions never grant Knowledge or authorize consequences.
- Validate extracted WorldDelta before applying it. Do not silently swallow unknown or dangerous semantic errors. Keep diagnostics for rejected or repaired changes.
- Consequence-first playability (#250): optional narrative audit, general uncertainty and an unreferenced inventory of everyday actions do not gate an ordinary turn. They confer no canonical authority. Significant player decisions and domain changes still require validated sources; never discard a declared substantial outcome merely to save its prose. Known input-only diagnostic(s) fields are non-executable warnings, not changes.
- #251: preserved-meaning target-set mismatches are repairable Extraction inconsistencies, not proof of an invalid Narrative. Optional continuity annotations lose their own authority on rejection, never a domain consequence. Movement owns the route and explicit completed_arrival/departure; no duplicate arrival Event is mandatory. Validate player authority once from explicit input or a verified PlayerAction (direct or accepted Event link); supplied sources must not contradict geography, contact or chronology. End membership/absence alone proves no relocation. Calendar normalizes structured weekday IDs, preserves an existing occurrence's date on time-only refinement, and dates past scenes across jumps without rewriting snapshots.
- Independent background failures discard that candidate only, preserving valid foreground in the same atomic commit. Cancellation, stale revisions, persistence failures and unresolved mandatory time boundaries remain failures. Scheduling consideration timestamps follow snapshots/rollback; an attempt is not an outcome. LTA repair shares the existing total call cap and reports rejected and unattempted causes separately.
- Preserve turn/variant lineage, before/after snapshots, rollback behavior, and atomic persistence. Regeneration must use the recorded original context, not silently reconstructed later context.
- Keep existing saves compatible. Do not rewrite historical snapshots as a migration shortcut.

## LLM integration
- Do not add LLM calls where deterministic code suffices. Avoid redundant retries, unnecessary context, and token-expensive workflows.
- Preserve provider abstraction, model selection, streaming behavior, and per-stage configuration where relevant.
- Record actual attempts, token usage, cost estimates, and diagnostics through existing instrumentation. Do not invent usage data.
- Never expose API keys to the browser, logs, prompts, or stored request diagnostics.

## Data integrity and compatibility
- Treat SQLite schema changes as migrations. Preserve user data and existing save/load behavior.
- Use transactions for multi-step state updates and maintain revision/concurrency protections.
- Never delete or silently reshape persisted game state to make a new feature pass.
- Validate IDs, references, and cross-entity consistency at appropriate boundaries.

## Frontend
- Preserve responsive desktop/mobile behavior and existing theme/skin architecture.
- Avoid duplicating entire screens per theme or mode where shared components suffice.
- Maintain usable streaming, stable scroll position, and accessibility for interactive controls when touched.
- Do not add native browser prompts/menus as substitutes for existing application UI without explicit approval.

## Testing and delivery
- Add or update focused automated tests for behavior changes and regressions, especially state transitions, player agency, migrations, and deterministic rules.
- Run relevant backend tests and frontend checks when available; frontend scripts include `npm run build` and `npm run test:e2e`. Inspect repository configuration for backend test commands rather than assuming one.
- Never claim tests passed if they were not run. Report exact commands, results, and blockers.
- In the final report, summarize changed files, behavioral impact, compatibility/migration implications, tests, and remaining risks.
- Do not create unrelated PRs, merge branches, or modify issue scope without explicit instruction.

## UI/UX testing and artifact policy
- Verify UI/UX changes in a real browser, not solely through builds or unit tests. Check a minimal representative set of relevant viewports, skins, and interaction states.
- Screenshots may be captured temporarily for internal visual comparison, but do not commit them by default. Keep temporary screenshots, logs, videos, and performance traces outside the repository or in ignored paths.
- Do not generate or retain video recordings unless explicitly requested or needed to diagnose a specific animation, streaming, or interaction defect.
- Avoid exhaustive combinations of screenshot fixtures and duplicate QA artifacts. Expand coverage only when a specific risk or failure justifies it.
- Commit only necessary source changes, focused automated tests, and concise documentation. Summarize browser checks and outcomes in the PR description rather than attaching bulk evidence.
- If an issue explicitly requires visual evidence, provide the smallest set needed for acceptance. If its artifact requirements conflict with this policy, follow the issue and call out the extra cost or propose reducing the scope before generating bulk artifacts.
- Prioritize implementation quality and functional regression coverage over the volume of QA documentation. Do not skip necessary testing merely to reduce artifact output.

## Extraction/10 policy for #263
- For new Narrative turns, #263 Extraction/10 publishes the author's original prose as a playable variant before optional interpretation. Literary history records events. Structured canon supplies mechanics, with explicit player edits and individual knowledge respected on the selected branch.
- Extraction/10 applies independent valid changes. Diagnose rejected records without forcing an Extraction repair or a new Narrative. Ordinary movement and perceptions need actor, destination or proposition and recipient IDs. The older semantic rejection, proof and repair requirements below describe recorded contracts through Extraction/9.
- On Extraction/10, physical scene membership records a position. Bounded NPC relationship changes can refer to the published turn. Explicit event references must resolve, and controlled-actor protections continue to apply. Narrative authors optional actions after the prose. Extraction only binds suggestions actually received.
- A SQLite failure or stale revision must remain visible. Recover completed text through the same job/variant lineage and fence every canonical write.
