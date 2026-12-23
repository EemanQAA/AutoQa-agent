# Team split: who owns what

AutoQA is three agent-based parts on one shared core. Each person owns a folder, presents it, and can
answer questions on it. Replace "Person 1/2/3" with your names.

```
            ┌────────────── Person 3: warroom/ (pipeline, dashboard, evaluation, alerts) ──────────────┐
 browser ─▶ │ Person 1: testing/          ─▶  Person 2: fixing/                                         │ ─▶ report, PR, Slack/n8n
            │ Planner → Explorer agent        Detective → Fix agent ⇄ Verifier → Pattern Hunter         │
            └──────────────────────── core/: agent loop, LLM wrapper, events, app runner ───────────────┘
```

## Person 1: Testing agent (`autoqa/testing/`)

| File | What it does |
|---|---|
| `explorer_agent.py` | **The Explorer agent.** Its tools: `open_page`, `click_link`, `submit_form`, `new_session(warm_up)`, `set_viewport`, `list_forms`, `get_coverage`, `report_bug`. It decides each step itself. |
| `browser.py` | Playwright wrapper. It also handles single-page apps (background API calls, inputs outside forms, view buttons), saved logins (`--auth`) and CAPTCHA detection. Every action gets an `X-Request-ID`, is recorded as a replayable HTTP step, updates the live screenshot, and is checked for crashes automatically |
| `planner.py` | Turns a vague bug report ("checkout breaks on mobile sometimes") into focus areas, a viewport and test steps |
| `coverage_view.py`, `covrun.py` | Runs the app under coverage, so the Explorer can see which functions have never run |
| `offline_brain.py` | The rule-based strategy used without an API key |
| `sweep.py` | Systematic non-AI pass. Used as a baseline and for black-box scans |

**Demo:** `python -m autoqa run demo_app --offline --dashboard --report "checkout feels broken on mobile sometimes"`. Point at the Explorer's thoughts in the feed and at the coverage bar climbing (44% → 90%+).

**Be ready to explain:**
- How a click becomes a line of code. The request ID goes in the header, and the app writes it into the log.
- Why it builds up state first. Some bugs (the empty coupon) only appear with items in the cart. The agent notices that a form crashes even with valid input, then retries it after using the app normally.
- How it catches a bug that doesn't crash. It compares the link it clicked with the page heading (the product page showing the wrong product).
- Why coverage helps. It shows which functions have never run, so tests go where the untested code is.

**Your own next tasks** (to show your contribution): an LLM-picked list of edge cases per field, a mobile-only layout check (elements overflowing the screen), coverage targets per route.

## Person 2: Fixing agent (`autoqa/fixing/`)

| File | What it does |
|---|---|
| `detective.py` | Follows a request ID through the log, finds the deepest stack frame in the project's own code, and returns the file, line, function and code |
| `fix_agent.py` | **The Fix agent.** Its tools: `read_file`, `grep`, `run_python`, `replay_failing_steps`, `record_hypothesis`, `write_test`, `write_patch`, `run_tests`, `submit_fix`, `give_up`. It works in its own sandbox copy. |
| `verifier.py` | **The independent skeptic.** In a fresh copy it checks that (1) the new test fails on the old code, (2) all tests pass after the patch, and (3) replaying the original browser steps no longer fails |
| `patterns.py` | Memory of bug patterns, plus the Hunter that finds the same patterns in code the Explorer never reached. Suspects must be proven with a failing test before anything is fixed |
| `patching.py` | Replaces a single function safely (syntax-checked) |
| `single_shot.py` | One-prompt fixer with no tools and no Verifier. **This is the baseline** in the evaluation |
| `offline_brain.py`, `offline_data.py` | Scripted brain and prepared answers for the demo shop without an API key |

**Demo:** open a bug card on the dashboard or in the report:
- **BUG apply_coupon:** hypothesis #1 is *rejected* by running code, and #2 is confirmed.
- **BUG search_products:** the agent's own test run catches an incomplete patch.
- **BUG parse_quantity:** the Verifier rejects a test that passes on the buggy code.
- The last 3 bugs were found by **pattern hunting** in an internal API with no links to it.

**Be ready to explain:**
- Why the Verifier is separate from the Fix agent. An agent shouldn't grade its own work, and fluent output isn't proof.
- Why the test must fail before the fix. Otherwise it proves nothing.
- How hunting avoids false fixes. Every suspect has to fail a test first, and if it doesn't, the agent gives up on it.

**Your own next tasks:** let the Fix agent patch more than one function, add a check that a fix doesn't slow the app, use `git blame` in the trace.

## Person 3: Platform and evaluation (`autoqa/warroom/`, `demo_app/`, `integrations/`)

| File | What it does |
|---|---|
| `pipeline.py` | Runs everything in order: explore → trace and group → fix → hunt → re-test → report |
| `dashboard.py`, `dashboard.html` | **Live war-room dashboard** with the browser view, agent feed, hypotheses, coverage and bug board. `autoqa replay` plays a finished run back (a backup if the live demo fails) |
| `evaluate.py` | Scores against `demo_app/eval/answer_key.json`, next to three baselines: the single-shot fixer, the sweep and a random crawler |
| `report.py` | `report.html`, `report.md` (used as the PR description) and `findings.json` |
| `notify.py`, `git_ops.py` | Slack and webhook alerts; `--apply` commits each fix with its test, and `--pr` opens a GitHub PR |
| `blackbox.py`, `auth.py` | `autoqa scan URL`: the Explorer agent on any site you have permission to test (finds bugs, no fixing). `autoqa login URL` saves your own login for `--auth` |
| `../../demo_app/` | TechMart shop with **20 planted bugs**: 17 reachable from the site, 3 hidden in the API. Includes the answer key and the ground-truth tests |
| `../../integrations/n8n_autoqa_workflow.json` | Import into n8n: a nightly run and Slack alerts based on the result |

**Demo:** run `python -m autoqa eval demo_app --offline` and show the table, then the dashboard, then `--apply` making one commit per fix.

**Be ready to explain:**
- How you know it works. The ground-truth tests, which no agent sees, decide whether each fix is correct.
- What the baselines show. A random crawler and a fixed edge-case list miss bugs (and can't reach hidden code), while one-shot fixing ships broken patches that the Verifier would have blocked.
- How it fits a real team. Nightly n8n run → Slack alert → PR with evidence.

**Your own next tasks:** run the evaluation with a real model and put the table in the slides, add a second demo app, add a "time to fix" chart to the dashboard.

## Shared core (`autoqa/core/`): everyone should understand it

- `agent.py`: the agent loop. Each step the brain returns `{thought, action, args}`, a tool runs, and the result goes back. `LLMBrain` works with any model as plain JSON (Gemini, Groq, OpenAI, Anthropic, Ollama). `ScriptedBrain` is used offline.
- `llm.py`: the provider wrapper. `target.py`: starts the app (optionally under coverage), makes sandbox copies and runs the tests. `events.py`: the feed and live state behind the terminal, dashboard and report.

## Honest limits to mention

- **Offline mode** (`--offline`): the Explorer follows a fixed strategy, and the Fix agent's knowledge is prepared for the demo shop. Every step still really runs, and the Verifier is real. For the real AI reasoning, run with a key (Gemini's free tier works).
- Python apps only for tracing and fixing (Flask-style logging with request IDs). Black-box scanning works on any site.
- It only fixes one function per bug.
