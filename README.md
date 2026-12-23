# AutoQA Agent: Test. Trace. Fix.

A team of AI agents that does QA on a web app by itself. It tests the app in a real browser, follows every failure through the server logs to the exact line of code, investigates the cause like an engineer, fixes it, and proves the fix with an independent check. Then it hunts for the same mistake in code nobody has reached yet.

```
 Planner ─▶ Explorer agent ─▶ Log Detective ─▶ Fix agent ⇄ Verifier ─▶ Pattern Hunter ─▶ re-test ─▶ report / PR / Slack
 (bug report) (browser, coverage) (request ID → file:line) (tools, hypotheses) (3 checks) (unreached code)
```

| Agent | What it does |
|---|---|
| **Planner** | Turns a vague report ("checkout feels broken on mobile sometimes") into focus areas, a viewport and test steps. |
| **Explorer** | Drives a real browser with its tools (open page, click, submit form, new session, viewport, coverage, report bug), choosing each step itself. It aims at code that coverage shows has never run, tries edge cases on every field, builds up state (cart, login) when a form crashes even with valid input, and reads pages to catch wrong results that don't crash. |
| **Log Detective** | Every browser action carries an `X-Request-ID` that the app writes into its log. It follows the ID to the stack trace and the deepest frame in your code, then groups duplicates (64 failing actions → 20 bugs). |
| **Fix agent** | Investigates with tools (read file, grep, run Python, replay steps). It states hypotheses and tests them by running code, then writes a regression test and a patch, runs the suite, and submits the fix. |
| **Verifier** | The independent skeptic. It accepts a fix only if (1) the new test **fails** on the old code, (2) all tests pass after the patch, and (3) replaying the original browser steps no longer fails. Rejections go back to the Fix agent. |
| **Pattern Hunter** | Remembers each bug pattern and searches unreached code for the same mistake. Every suspect must fail a test before it can be fixed. |

Team split and presentation notes: **[TEAM.md](TEAM.md)**.

## Quick start (no API key)

```bash
pip install -r requirements.txt
python -m playwright install chromium
python -m autoqa ui            # opens http://127.0.0.1:8765 : pick the app, click "Start run", watch it live
```

The same from the terminal: `python -m autoqa run demo_app --offline --dashboard`.
On Windows use `py` instead of `python` if `python` isn't found. On Mac/Linux you may need `python3`.

The demo app (`demo_app/`, TechMart) has **20 planted bugs**: 17 reachable from the website and 3 hidden in an internal API with no links to it. The answer key is in `demo_app/eval/`, and no agent can see that folder.

Results of an offline run:

- **Found:** all 20 bugs. The Explorer found the 17 reachable ones, coverage went from 44% to 90%, and pattern hunting found the 3 hidden ones.
- **Fixed:** all 20, verified. The ground-truth tests pass for all 20.
- **Re-test:** the patched app is explored again from scratch. Anything new is fixed too, then re-tested (up to 3 rounds). 0 bugs left.
- **Safety net:** 1 wrong hypothesis was ruled out by running code, and 1 weak test was rejected by the Verifier.
- **Time:** about 4 minutes on 2 CPU cores.

> **What `--offline` means.** Without a model, the Explorer follows a fixed strategy, and the Fix agent's knowledge (hypothesis wording, test and patch code) is prepared for the demo shop. Every step still really runs: the browser, coverage, log tracing, running the reproductions, the test suites, the Verifier and the replays. With a key, a model makes every decision instead (same tools, same Verifier).

## With a real model

1. Open `autoqa_keys.py` (in the `autoqa-agent` folder) and paste your keys between the quotes:
   ```python
   GEMINI_API_KEY = "your-gemini-key"
   GROQ_API_KEY = "your-groq-key"
   ```
2. (Or, if you prefer, put the same values in a `.env` file. See `.env.example`.)
3. Run `python -m autoqa check-ai` to check both keys answer, then `python -m autoqa ui`. The page picks up your keys by itself and never asks for one.

If Gemini fails during a run (rate limit, daily quota, outage), AutoQA retries once, then switches to Groq automatically for the rest of the run. The feed and report show the switch. Providers: `gemini`, `groq`, `openai`, `openrouter`, `anthropic`, and `ollama` (local). Never upload `autoqa_keys.py` or `.env` with real keys anywhere. Both are in `.gitignore`.

## Commands

| Command | |
|---|---|
| `autoqa check-ai` | Sends one tiny request to your main and fallback AI provider and shows whether each answered (and how fast) |
| `autoqa ui` | Web page: choose the app, type an optional bug report, click Start, watch the war room, open the report |
| `autoqa run APP` | Full loop. Add `--report "..."` to start from a bug report, `--dashboard` for the live war room, `--sweep` to add the systematic pass, or `--no-fix` / `--no-hunt` / `--no-retest` to skip steps |
| `autoqa run APP --apply [--pr]` | Commit each verified fix with its test to a new `autoqa/fixes-*` branch, and optionally open a GitHub PR with the report as its description. Without `--apply`, your code is never touched |
| `autoqa eval APP` | Score against the answer key, next to the baselines (see below) |
| `autoqa replay RUN_DIR` | Play a finished run back on the dashboard, a backup for live demos |
| `autoqa scan URL --i-have-permission` | Black-box mode on any site you have permission to test: the Explorer agent finds bugs (no fixing). Add `--auth auth.json` for pages behind a login, `--report "..."` to focus |
| `autoqa login URL` | Opens a browser window: you log in yourself (CAPTCHA, codes and all), AutoQA saves the session to `auth.json` for `--auth` |

Alerts: set `SLACK_WEBHOOK_URL` and/or `AUTOQA_WEBHOOK_URL`. For a nightly run with Slack alerts, import `integrations/n8n_autoqa_workflow.json` into n8n. That workflow is a template and hasn't been tested on an n8n server.

## Evaluation

`autoqa eval demo_app` compares:

- **Detection:** AutoQA, against the systematic sweep (a fixed edge-case list with no AI) and a random crawler with the same number of browser actions.
- **Fixing:** the Fix agent with the Verifier, against a single-shot fixer (one answer per bug, no tools, nothing checks it).

"Fixed correctly" is decided by the hidden ground-truth tests. The results are in `evaluation.md` and at the top of `report.html`.

## Your own app

1. Add `autoqa.toml` (see `demo_app/autoqa.toml`): the start command, test command and source folders.
2. Log the request ID. Read `X-Request-ID` (or create one) and write it, with the traceback, into crash log lines. The middleware at the top of `demo_app/shop/app.py` is about 20 lines of Flask.

## Layout

```
autoqa/core/      agent loop (LLMBrain / ScriptedBrain), LLM wrapper, events, app runner + coverage   (shared)
autoqa/testing/   Explorer agent, browser session, planner, coverage view, sweep                      (Person 1)
autoqa/fixing/    Detective, Fix agent, Verifier, pattern memory + hunter, single-shot baseline      (Person 2)
autoqa/warroom/   pipeline, CLI, live dashboard, report, evaluation, alerts, git/PR, black-box scan   (Person 3)
demo_app/         TechMart with 20 planted bugs, answer key, ground-truth tests
demo_spa/         TechMart Lite: single-page app (JSON API, no <form> tags, login wall, CAPTCHA form)
integrations/     n8n workflow
tests_autoqa/     tests of AutoQA itself (including the real-model code path with a fake model)
```

## Modern sites, logins and CAPTCHAs

- **Single-page apps (React, Vue, plain JS):** AutoQA watches background API calls (fetch/XHR), so a failing API call counts as a bug even when the page doesn't reload. It also tests input boxes that aren't inside a `<form>`, and presses buttons that open views. API calls are recorded too, so the Verifier can replay them. `demo_spa/` is a small test app built this way.
- **Logins:** run `autoqa login https://site` and log in yourself in the window that opens, then pass `--auth auth.json` to `scan` or `run`. AutoQA never types your password. Keep `auth.json` private, because it acts as you on that site.
- **CAPTCHAs:** AutoQA detects them and skips that form. It never tries to solve or get around one. A CAPTCHA on the login page is fine, because you solve it yourself during `autoqa login`.
- **Safety:** AutoQA never presses buttons like delete, pay, log out or unsubscribe. Scanning requires `--i-have-permission`, or the permission box on the web page.

## Limits

- Tracing and fixing work for Python apps that log request IDs (`demo_app/` and `demo_spa/` show how). Black-box scanning works on any site.
- Offline mode has prepared fix answers for `demo_app` only. Fixing any other app needs a model (for example a free Gemini key).
- Black-box mode has no code coverage, because it can't see the server.
- The Fix agent changes one function per bug.
- It runs code written by a model, so only use it on your own app, in a sandbox or VM.
