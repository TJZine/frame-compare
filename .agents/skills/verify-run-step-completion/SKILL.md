---
name: verify-run-step-completion
description: Check exception precedence and terminal progress status when changing RunSteps.run or StepCompletion.write in Frame Compare.
---

# Verify run-step completion

From the checkout root, run the bounded model against the real step runner. The
regular CI pytest job collects this file on every PR.

```sh
uv run --no-sync pytest -q tests/orchestration/test_run_step_completion_model.py
```

When a failed step also encounters an ordinary progress-write error, keep its
exception and terminal status. A completion interrupt takes precedence over an
ordinary step failure. An alignment cleanup failure survives either kind of
completion error. A completion write that fails after success
or a handled warning must itself surface, even inside a caller's exception handler.

The executable transition table in
`tests/orchestration/test_run_step_completion_model.py` models one admitted,
warn-only alignment step. Its paths start at the body, pass through the success
description and progress advance when reachable, and end with one completion
write. Pytest replays all six terminal paths with both ordinary write outcomes
and both caller contexts on production code. Interrupting completion is also
tested after a failed advance or failed alignment cleanup. The fixture controls the callbacks and
compares the exception object, progress events, and return value. The scope
includes a body raising cancellation. Timing of incoming task cancellation,
native cleanup, persisted run records and terminal rendering have separate
integration coverage.

On the base branch, find the last verification update with
`git log -1 --format=%H -- .agents/skills/verify-run-step-completion/SKILL.md`.
Review `RunSteps.run`, `RunSteps._raised_status` and `StepCompletion.write` in
`src/frame_compare/orchestration/execution.py` when those paths change.
The module-level `run_selection_steps` supplies the production fatal-error policy
for alignment.

A failing case name gives the caller context, completion write result and
ordered callback outcomes. For example, on the parent of the fix in PR #187,
`a9b82f13`, `normal-caller-OSError-body.cleanup-error` observed an
`OSError` in place of `AudioAlignmentCleanupError`. The later `e692e4ae`
implementation still lost errors from the description and progress advance.
Fetch the historical controls with
`git fetch origin refs/pull/187/head refs/pull/188/head`.
To replay either version, create a disposable worktree at that commit, copy the
current model file into its corresponding tests directory, run
`uv sync --group dev --frozen` there, then run the model command.

For a changed contract, compare the shortest failing trace with the production
callback order and the outcome the caller should receive. Update the transition
relation and adapter together when that contract changes. Recheck the source mapping and replay a historical failure before recording
any change to the model’s coverage here.
