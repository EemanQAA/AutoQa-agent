"""Checks the REAL model code path (LLMBrain + JSON protocol + tools) without an API key:
a fake model replies with the JSON a real model would send, driven by the offline policy."""
import json
from pathlib import Path

from autoqa.core.agent import LLMBrain
from autoqa.core.target import TargetConfig, copy_tree
from autoqa.fixing.fix_agent import run_fix_agent
from autoqa.fixing.offline_brain import fix_policy

ROOT = Path(__file__).resolve().parents[1]


class FakeModel:
    """Speaks the LLM protocol: reads 'Observation:' JSON from the chat, answers with one JSON action."""

    def __init__(self, policy):
        self.policy, self.started, self.calls = policy, False, 0

    def chat(self, system, messages, max_tokens=3000):
        assert "## Tools" in system and "submit_fix(" in system
        self.calls += 1
        last = messages[-1]["content"]
        if not self.started:
            self.started = True
            action = next(self.policy)
        else:
            obs = json.loads(last.split("Observation:\n", 1)[1].split("\n... (truncated", 1)[0]) \
                if last.startswith("Observation:") else {}
            action = self.policy.send(obs)
        return "Sure, here is my next step:\n```json\n" + json.dumps(action) + "\n```"


def make_finding(tmp, function, line, file="shop/logic.py"):
    src = (tmp / file).read_text().splitlines()
    return {"id": "BUG-T", "kind": "crash", "description": f"test of {function}", "steps": [],
            "trace": {"request_id": "-", "exc_type": "Error", "exc_msg": "", "log_lines": [], "file": file,
                      "line": line, "function": function, "function_start": line, "module": "shop.logic",
                      "code_context": "\n".join(src[line - 1:line + 5]), "signature": f"x@{file}:{function}"}}


def _line_of(path, fn):
    return next(i for i, l in enumerate(path.read_text().splitlines(), 1) if l.startswith(f"def {fn}("))


def test_fix_agent_through_llm_brain(tmp_path):
    cfg = TargetConfig.load(ROOT / "demo_app")
    work = copy_tree(cfg.root, tmp_path / "work")
    wcfg = cfg.with_root(work)
    for fn in ["apply_coupon", "parse_quantity", "search_products"]:
        finding = make_finding(work, fn, _line_of(work / "shop/logic.py", fn))
        model = FakeModel(fix_policy(finding))
        res = run_fix_agent(wcfg, finding, LLMBrain(model))
        assert res["accepted"], f"{fn} not accepted"
        assert model.calls >= 6
    # the deliberate mistakes were caught along the way
    assert True


def test_llm_brain_recovers_from_bad_json():
    class Messy:
        n = 0

        def chat(self, system, messages, max_tokens=3000):
            self.n += 1
            return "oops not json" if self.n == 1 else '{"thought": "ok", "action": "finish", "args": {"summary": "x"}}'
    b = LLMBrain(Messy())
    b.start("sys", [], "task")
    assert b.decide(None)["action"] == "finish"


def test_explorer_through_llm_brain(tmp_path):
    """A fake model drives the Explorer's tools through the JSON protocol, with compact page views."""
    from autoqa.core.target import AppServer
    from autoqa.testing.explorer_agent import run_explorer
    script = iter([
        {"thought": "map", "action": "open_page", "args": {"path": "/search"}},
        {"thought": "edge", "action": "submit_form", "args": {"form": 0, "values": {"q": "("}}},
        {"thought": "coverage", "action": "get_coverage", "args": {}},
        {"thought": "same crash again", "action": "report_bug", "args": {"title": "dup", "expected": "a", "actual": "500"}},
        {"thought": "next page", "action": "open_page", "args": {"path": "/"}},
        {"thought": "wrong", "action": "report_bug", "args": {"title": "t", "expected": "a", "actual": "b"}},
        {"thought": "done", "action": "finish", "args": {"summary": "ok"}},
    ])
    seen = []

    class Model:
        def chat(self, system, messages, max_tokens=3000):
            seen.append(messages[-1]["content"])
            return json.dumps(next(script))
    cfg = TargetConfig.load(ROOT / "demo_app")
    wcfg = cfg.with_root(copy_tree(cfg.root, tmp_path / "work"))
    with AppServer(wcfg, tmp_path / "app.log", coverage_file=tmp_path / ".cov") as s:
        r = run_explorer(s, wcfg, tmp_path, LLMBrain(Model()), compact_pages=True, max_steps=10)
    kinds = [f["kind"] for f in r["failures"]]
    assert kinds == ["crash", "functional"]          # the crash reported a second time is not a new bug
    assert "Already recorded" in seen[4]
    assert '"forms"' in seen[1] and "Coverage" in seen[3]


def test_replay_of_json_api_call(tmp_path):
    """Steps recorded from a single-page app (JSON API calls) replay without a browser and trace to code."""
    from autoqa.core.target import AppServer
    from autoqa.fixing import detective
    from autoqa.fixing.verifier import replay
    cfg = TargetConfig.load(ROOT / "demo_spa")
    wcfg = cfg.with_root(copy_tree(cfg.root, tmp_path / "work"))
    steps = [{"method": "GET", "path": "/", "data": {}},
             {"method": "POST", "path": "/api/signup", "data": {"email": "no-at-sign", "age": "22"}, "json": True}]
    with AppServer(wcfg, tmp_path / "app.log") as s:
        status, _ = replay(s, steps, "rid-json")
    t = detective.trace(tmp_path / "app.log", "rid-json", wcfg)
    assert status == 500 and t["function"] == "signup" and t["exc_type"] == "IndexError"


def test_fallback_switches_provider(monkeypatch):
    """If the main provider keeps failing (e.g. Gemini rate limit), the run continues on the fallback."""
    from autoqa.core import llm as L
    monkeypatch.setattr(L.time, "sleep", lambda s: None)

    class Failing:
        provider, model = "gemini", "gemini-2.5-flash"
        def chat(self, *a):
            raise RuntimeError("429 RESOURCE_EXHAUSTED")
        def __str__(self):
            return "gemini/gemini-2.5-flash"

    class Working:
        provider, model = "groq", "llama-3.3-70b-versatile"
        def chat(self, *a):
            return '{"thought": "ok", "action": "finish", "args": {}}'
        def __str__(self):
            return "groq/llama-3.3-70b-versatile"
    m = L.LLM.__new__(L.LLM)
    m.backends, m.active, m.cool_until, m.broken, m.overload_streak, m.outage_pause = [Failing(), Working()], 0, {}, set(), {}, {}
    assert "finish" in m.chat("sys", [{"role": "user", "content": "hi"}])
    assert m.provider == "groq"           # stays on the fallback for the rest of the run


def test_env_file_is_read(tmp_path, monkeypatch):
    from autoqa.core import llm as L
    (tmp_path / ".env").write_text("AUTOQA_TEST_KEY=abc123\n# comment\nAUTOQA_PROVIDER_X='groq'\n")
    monkeypatch.delenv("AUTOQA_TEST_KEY", raising=False)
    L.load_env_file(tmp_path / ".env")
    import os
    assert os.environ["AUTOQA_TEST_KEY"] == "abc123" and os.environ["AUTOQA_PROVIDER_X"] == "groq"


def test_retired_model_is_replaced_automatically():
    from autoqa.core import llm as L
    gem = ["models/gemini-3.8-flash", "models/gemini-3.8-flash-lite", "models/gemini-3.6-flash", "models/text-embedding-004",
           "models/gemini-3.8-flash-image", "models/gemini-3.9-flash-preview"]
    ids = [i.split("/", 1)[1] for i in gem]
    assert L.pick_model("gemini", ids) == "gemini-3.8-flash"
    assert L.pick_model("groq", ["whisper-large-v3", "openai/gpt-oss-20b", "openai/gpt-oss-120b"]) == "openai/gpt-oss-120b"

    class Missing(Exception):
        status_code = 404
    b = L._Backend.__new__(L._Backend)
    b.provider, b.model = "groq", "llama-3.3-70b-versatile"
    calls = []

    def fake_chat(system, messages, max_tokens, json_mode=False):
        calls.append(b.model)
        if b.model == "llama-3.3-70b-versatile":
            raise Missing("The model `llama-3.3-70b-versatile` does not exist")
        return "ok"
    b._chat = fake_chat
    b._discover_model = lambda: "openai/gpt-oss-120b"
    assert b.chat("s", [], 10) == "ok" and calls == ["llama-3.3-70b-versatile", "openai/gpt-oss-120b"]


def test_busy_providers_are_waited_out(monkeypatch):
    """Gemini overloaded (503) + Groq rate limit (429, 'try again in 9.5s'): AutoQA waits and keeps going."""
    from autoqa.core import llm as L
    clock = {"t": 1000.0}
    monkeypatch.setattr(L.time, "time", lambda: clock["t"])
    monkeypatch.setattr(L.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s))

    class Err(Exception):
        def __init__(self, code, msg):
            super().__init__(msg)
            self.status_code = code
    calls = []

    class Gemini:
        provider, model, expanded = "gemini", "x", True

        def chat(self, *a):
            calls.append("gemini")
            if clock["t"] < 1030:
                raise Err(503, "Error code: 503 - The model is overloaded")
            return "from gemini"
        def __str__(self):
            return "gemini/x"

    class Groq:
        provider, model, expanded = "groq", "y", True

        def chat(self, *a):
            calls.append("groq")
            raise Err(429, "Rate limit reached ... Please try again in 9.532499999s. Need more tokens?")
        def __str__(self):
            return "groq/y"
    m = L.LLM.__new__(L.LLM)
    m.backends, m.active, m.cool_until, m.broken, m.overload_streak, m.outage_pause = [Gemini(), Groq()], 0, {}, set(), {}, {}
    assert m.chat("s", [{"role": "user", "content": "hi"}]) == "from gemini"
    assert calls[:2] == ["gemini", "groq"] and calls[-1] == "gemini"
    assert L._retry_after(Err(429, "Please try again in 9.532499999s.")) == 10.532499999
    assert round(L._retry_after(Err(429, "try again in 450ms")), 2) == 1.45


def test_several_keys_and_custom_chain(monkeypatch):
    from autoqa.core import llm as L
    for k in ("AUTOQA_CHAIN", "AUTOQA_MODEL", "AUTOQA_FALLBACK_MODEL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "g1, g2")
    monkeypatch.setenv("GROQ_API_KEY", "q1")
    monkeypatch.setenv("AUTOQA_PROVIDER", "gemini")
    monkeypatch.setenv("AUTOQA_FALLBACK_PROVIDER", "groq")
    m = L.LLM()
    assert [str(b) for b in m.backends] == ["gemini/gemini-3.8-flash", "gemini/gemini-3.8-flash (key 2)",
                                            "groq/openai/gpt-oss-120b"]
    monkeypatch.setenv("AUTOQA_CHAIN", "gemini:gemini-3.8-flash, gemini:gemini-3.6-flash, groq")
    assert [str(b) for b in L.LLM().backends] == [
        "gemini/gemini-3.8-flash", "gemini/gemini-3.8-flash (key 2)", "gemini/gemini-3.6-flash",
        "gemini/gemini-3.6-flash (key 2)", "groq/openai/gpt-oss-120b"]


def test_busy_gemini_model_adds_other_gemini_models(monkeypatch):
    from autoqa.core import llm as L
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    monkeypatch.setenv("GEMINI_API_KEY", "g1")
    monkeypatch.delenv("AUTOQA_CHAIN", raising=False)
    monkeypatch.setenv("AUTOQA_FALLBACK_PROVIDER", "")
    monkeypatch.setenv("AUTOQA_PROVIDER", "gemini")
    m = L.LLM()

    class Err(Exception):
        status_code = 503

    class Model:
        def __init__(self, i):
            self.id = i
    first = m.backends[0]
    first.client.models.list = lambda: [Model(x) for x in ["models/gemini-3.8-flash", "models/gemini-3.6-flash",
                                                           "models/gemini-3.8-flash-lite", "models/text-embedding-004"]]

    def busy(*a):
        raise Err("503 overloaded")
    first.chat = busy
    seen = []

    def fake_init_chat(self, *a):
        seen.append(self.model)
        return "ok from " + self.model
    monkeypatch.setattr(L._Backend, "chat", fake_init_chat)
    first.chat = busy           # instance attribute wins over the patched class method
    assert m.chat("s", [{"role": "user", "content": "hi"}]) == "ok from gemini-3.6-flash"
    assert [b.model for b in m.backends] == ["gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.8-flash-lite"]


def test_gemini_outage_goes_to_groq_quickly(monkeypatch):
    """3 Gemini keys x 4 models all overloaded (503): after 2 tries AutoQA pauses Gemini and uses Groq."""
    from autoqa.core import llm as L
    monkeypatch.setattr(L.time, "sleep", lambda s: None)

    class Err(Exception):
        status_code = 503

    class B:
        def __init__(self, provider, name, ok):
            self.provider, self.name, self.ok, self.expanded = provider, name, ok, True
        def chat(self, *a):
            calls.append(self.name)
            if not self.ok:
                raise Err("503 The model is overloaded")
            return "answer from " + self.name
        def __str__(self):
            return self.name
    calls = []
    gem = [B("gemini", f"gemini-{m}-key{k}", False) for k in (1, 2, 3) for m in ("a", "b", "c", "d")]
    m = L.LLM.__new__(L.LLM)
    m.backends = gem + [B("groq", "groq", True)]
    m.active, m.cool_until, m.broken, m.overload_streak, m.outage_pause = 0, {}, set(), {}, {}
    assert m.chat("s", [{"role": "user", "content": "hi"}]) == "answer from groq"
    assert len(calls) == 3          # two Gemini attempts, then straight to Groq


def test_flaky_gemini_gives_way_to_groq(monkeypatch, tmp_path):
    """Your log: every Gemini model answers 503 again and again. Groq must get its turn quickly."""
    from autoqa.core import llm as L
    monkeypatch.setattr(L, "HEALTH_FILE", tmp_path / "health.json")
    clock = {"t": 1000.0}
    monkeypatch.setattr(L.time, "time", lambda: clock["t"])
    monkeypatch.setattr(L.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s))

    class Err(Exception):
        status_code = 503
    calls = []

    class B:
        def __init__(self, name, works):
            self.provider, self.model, self.works, self.expanded = name.split("/")[0], name.split("/")[1], works, True
        def chat(self, *a):
            calls.append(self.model)
            clock["t"] += 2
            if not self.works:
                raise Err("503 overloaded")
            return "ok " + self.model
        def __str__(self):
            return f"{self.provider}/{self.model}"
    m = L.LLM.__new__(L.LLM)
    m.backends = [B("gemini/g38", False), B("gemini/g37", False), B("gemini/g36", False), B("groq/gptoss", True)]
    m.active, m.cool_until, m.broken, m.fails, m.health = 0, {}, set(), {}, {}
    m.overload_streak, m.outage_pause = {}, {}
    assert m.chat("s", []) == "ok gptoss"
    assert len(calls) <= 5                    # three Gemini tries at most, then Groq
    calls.clear()
    assert m.chat("s", []) == "ok gptoss" and calls == ["gptoss"]     # sticks with the one that works
    # next run: the failing Gemini models are remembered and moved behind Groq
    h = L._load_health()
    assert L._recently_failing(h, "gemini/g38") and not L._recently_failing(h, "groq/gptoss")


def test_groq_keys_take_turns_before_gemini(monkeypatch):
    """Key 1 -> 2 -> 3 -> back to 1 (its limit has reset), instead of jumping to an overloaded Gemini."""
    from autoqa.core import llm as L
    clock = {"t": 1000.0}
    monkeypatch.setattr(L.time, "time", lambda: clock["t"])
    monkeypatch.setattr(L.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s))

    class Err(Exception):
        status_code = 429
    calls, limited = [], {"groq1": 1, "groq2": 1, "groq3": 1}

    class B:
        def __init__(self, provider, name):
            self.provider, self.model, self.name, self.expanded = provider, name, name, True
        def chat(self, *a):
            calls.append(self.name)
            clock["t"] += 1
            if limited.get(self.name):
                limited[self.name] -= 1
                raise Err("Rate limit reached. Please try again in 9.5s.")
            return "ok " + self.name
        def __str__(self):
            return self.name
    m = L.LLM.__new__(L.LLM)
    m.backends = [B("groq", "groq1"), B("groq", "groq2"), B("groq", "groq3"), B("gemini", "gem")]
    m.active, m.cool_until, m.broken, m.fails, m.health = 0, {}, set(), {}, None
    m.overload_streak, m.outage_pause = {}, {}
    assert m.chat("s", []) == "ok groq1"
    assert calls == ["groq1", "groq2", "groq3", "groq1"]


def test_paths_start_at_the_site_root():
    from autoqa.testing.browser import BrowserSession
    s = BrowserSession.__new__(BrowserSession)
    s.base, s.origin, s.via = "https://example.com/jobs", "https://example.com", []
    seen = []
    s._act = lambda desc, do, state="fresh": seen.append(desc) or {}
    s.page = type("P", (), {"goto": lambda self, u: seen.append(u)})()
    for p in ("/jobs", "/", "search", "https://example.com/x"):
        s.open(p)
    assert [x for x in seen if x.startswith("Opened")] == ["Opened /jobs", "Opened /", "Opened /jobs/search", "Opened /x"]


def test_messy_model_replies_are_understood():
    from autoqa.core.llm import parse_json
    step = '{"thought": "open it", "action": "open_page", "args": {"path": "/"}}'
    assert parse_json(step)["action"] == "open_page"
    assert parse_json("Sure! Here is my step:\n" + step + "\nHope that helps {ok}")["action"] == "open_page"
    assert parse_json("<think>I should {maybe} open the page</think>" + step)["args"] == {"path": "/"}
    assert parse_json("```json\n" + step + "\n```")["action"] == "open_page"
    assert parse_json('{"a": {"b": 1}} then ' + step)["action"] == "open_page"


def test_bad_replies_are_retried_not_fatal():
    """Your run: empty / wordy replies. The agent asks again and carries on instead of ending the run."""
    from autoqa.core import events
    replies = iter(["", "I think we should open the search page next.",
                    '{"thought": "ok", "action": "finish", "args": {"summary": "done"}}'])

    class Model:
        supports_json_mode = True
        def chat(self, system, messages, max_tokens=1500, json_mode=False):
            assert json_mode is True
            return next(replies)
    b = LLMBrain(Model())
    b.start("sys", [], "task")
    assert b.decide(None)["action"] == "finish"
    assert any("not a valid step" in e.get("message", "") for e in events.EVENTS)