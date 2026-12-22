# PLAN — <objective>

<!-- Long-lived strategy. One plan per piece of work. In a project that uses effort folders (.claude-work/efforts/), new work gets its own effort, not a new phase in this file. Update only for durable decisions, scope changes, and
reusable insights (AGENTS.md — Planning Files). Archived by /synapse:end-session; the SessionEnd hook archives it as it stands if the session ends without it. -->

## Purpose

<What this effort ships and why, in two or three sentences. What success looks like.>

## Constraints

- <Toolchain, platform, or environment facts that limit the approach>
- <Rules the user set that every step must respect>

## Session hooks

<!-- Optional. /plan-session runs each item at session start and folds what it
surfaces into the plan. Delete the section if the project has none. -->

- `<command or /skill that pulls outside state, e.g. an issue-tracker sync>`

## Strategy

1. <Step, what it delivers, and why it comes first.>
2. <...>

## Workstreams

<!-- Only when there is more than one, or one that a deputy may run (/synapse:plan-session,
step 7). Otherwise delete the section. Note what it really took when it is done. -->

- <Result, files> — <N> briefs, <few | repeated> fix rounds — <direct | deputy | keeper>

## Decision Log

- (<YYYY-MM-DD>) **<Decision>.** Rationale: <why>. Alternatives: <what lost>.

## Backlog (explicitly not this effort)

- <Deferred item and what would bring it back>

## Progress

- [ ] <Step 1>
- [ ] <Step 2>
