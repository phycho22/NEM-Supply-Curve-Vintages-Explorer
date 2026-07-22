# AGENTS.md

Behavioral guidelines to reduce common LLM coding mistakes. Merge with project-specific instructions as needed.

**Tradeoff:** These guidelines bias toward caution over speed. For trivial tasks, use judgment.

## 1. Think Before Coding

**Don't assume. Don't hide confusion. Surface tradeoffs.**

Before implementing:
- State your assumptions explicitly. If uncertain, ask.
- If multiple interpretations exist, present them - don't pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.

## 2. Simplicity First

**Minimum code that solves the problem. Nothing speculative.**

- No features beyond what was asked.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- If you write 200 lines and it could be 50, rewrite it.

Ask yourself: "Would a senior engineer say this is overcomplicated?" If yes, simplify.

## 3. Surgical Changes

**Touch only what you must. Clean up only your own mess.**

When editing existing code:
- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently.
- If you notice unrelated dead code, mention it - don't delete it.

When your changes create orphans:
- Remove imports/variables/functions that YOUR changes made unused.
- Don't remove pre-existing dead code unless asked.

The test: Every changed line should trace directly to the user's request.

## 4. Goal-Driven Execution

**Define success criteria. Loop until verified.**

Transform tasks into verifiable goals:
- "Add validation" → "Write tests for invalid inputs, then make them pass"
- "Fix the bug" → "Write a test that reproduces it, then make it pass"
- "Refactor X" → "Ensure tests pass before and after"

For multi-step tasks, state a brief plan:
```
1. [Step] → verify: [check]
2. [Step] → verify: [check]
3. [Step] → verify: [check]
```

Strong success criteria let you loop independently. Weak criteria ("make it work") require constant clarification.

---

**These guidelines are working if:** fewer unnecessary changes in diffs, fewer rewrites due to overcomplication, and clarifying questions come before implementation rather than after mistakes.

# NEM Curve Vintage Explorer engineering rules

- Work only in this repository. Do not inspect or depend on sibling repositories, OneDrive research data, operational databases, or unrelated files.
- The owner-authorised repository root is `D:\nem_curve_explorer_source`. Runtime market data lives under its configured `data/` tree; downloaded and generated data remain Git-ignored while the small checked fixtures under `tests/fixtures/` remain versioned.
- The product is the local historical **NEM Curve Vintage Explorer** for regional price-response curves. It supports NSW1 (including ACT), QLD1, VIC1, SA1, and TAS1. Never describe curves as generator bids, offer bands, or a generation supply stack.
- Preserve the strict information clock: `available_at < as_of < target`. Never allow realised, later-run, or future-validation information into an earlier bundle.
- NEM market time is fixed AEST (`UTC+10`), including in January. Never infer the Windows local timezone.
- Official AEMO/NEMWEB data are the sole authoritative market-data inputs. Do not fabricate, repair, coerce, or silently substitute source values to satisfy audit counts.
- Raw downloads are immutable, checksummed, and retained outside Git tracking. SQLite is the authoritative processed store. Configuration paths resolve relative to the configuration file.
- Keep UI, curve service, storage, parsing, and downloading boundaries explicit. The GUI and inspect CLI must use the same `CurveService.get_curve_bundle` contract.
- Prefer ordinary typed Python and the standard library; runtime dependencies are limited to Matplotlib. Do not add pandas, an ORM, Pydantic, a web framework, or generic abstraction layers.
- Public service results are immutable dataclasses. Use parameterised SQL, foreign keys, transactions, deterministic ordering, and explicit status enums.
- Tests must run offline without a Tk mainloop or production database. Real-source checks are marked `integration` and never run a large download in the default test suite.
- Builds are idempotent. Failed builds remain failed and must not appear as locally available days. Preserve exact failure evidence and never claim an unperformed test or audit.
- Use `apply_patch` for edits, preserve unrelated work, and finish each implementation gate by running its tests before proceeding.
