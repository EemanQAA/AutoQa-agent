"""One small wrapper over several LLM providers, with automatic switching.

Put keys in autoqa_keys.py (or .env). You can give SEVERAL keys per provider (each Google
project / Groq account has its own free limit), and optionally your own order of models.
When a model is rate-limited (429) or overloaded (503), AutoQA:
  1. tries the next key or model in the list (other Gemini models first, then the fallback provider),
  2. for Gemini, automatically adds other Gemini models your key can use (each has its own limit),
  3. waits exactly as long as the provider asks if everything is busy,
and only gives up on refused keys or after AUTOQA_PATIENCE seconds (default 240).
"""
import json
import os
import re
import threading
import time
from pathlib import Path

PROVIDERS = {
    # name: (base_url, api-key env var, default model)
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai/", "GEMINI_API_KEY", "gemini-3.8-flash"),
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY", "openai/gpt-oss-120b"),
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY", "gpt-4o-mini"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", "openai/gpt-4o-mini"),
    "ollama": ("http://localhost:11434/v1", None, "qwen2.5-coder:7b"),
    "anthropic": (None, "ANTHROPIC_API_KEY", "claude-sonnet-5-5"),
}


PROJECT = Path(__file__).resolve().parents[2]
CALL_TIMEOUT = float(os.environ.get("AUTOQA_TIMEOUT", "45"))   # seconds before one AI call counts as failed
KEY_NAMES = ("AUTOQA_PROVIDER", "AUTOQA_MODEL", "AUTOQA_FALLBACK_PROVIDER", "AUTOQA_FALLBACK_MODEL", "AUTOQA_CHAIN",
             "AUTOQA_AUTO_MODELS",
             "GEMINI_API_KEY", "GROQ_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY")


def load_keys_file():
    """Read keys typed into autoqa_keys.py (in the project folder). .env and real environment win."""
    p = PROJECT / "autoqa_keys.py"
    if not p.is_file():
        return
    scope = {}
    try:
        exec(compile(p.read_text(encoding="utf-8"), str(p), "exec"), scope)
    except Exception as e:
        print(f"Could not read {p.name}: {e}")
        return
    for k in KEY_NAMES:
        v = scope.get(k) or ""
        if isinstance(v, (list, tuple)):            # several keys / models: store comma-separated
            v = ",".join(str(x).strip() for x in v if str(x).strip())
        v = str(v).strip()
        if v and not os.environ.get(k):
            os.environ[k] = v


def load_env_file(path=None):
    """Read KEY=value lines from .env (current folder, then the project folder). Real environment wins.
    Also accepts .env.txt, because Windows Notepad often saves it under that name."""
    names = [".env", ".env.txt"]
    for p in ([Path(path)] if path else [d / n for d in (Path.cwd(), PROJECT) for n in names]):
        if not p.is_file():
            continue
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and v and not os.environ.get(k):
                os.environ[k] = v
        return p
    return None


load_env_file()
load_keys_file()


def keys_for(provider):
    """All keys given for a provider: GEMINI_API_KEY may hold several, separated by commas."""
    var = PROVIDERS[provider][1]
    if not var:
        return ["ollama"]
    return [k.strip() for k in re.split(r"[,\s]+", os.environ.get(var, "")) if k.strip()]


class _Backend:
    def __init__(self, provider, model=None, key=None, key_no=1):
        self.provider = provider.lower()
        self.low_effort = True
        self.expanded = False          # Gemini: other models already added for this key
        if self.provider not in PROVIDERS:
            raise SystemExit(f"Unknown provider '{self.provider}'. Choose from: {', '.join(PROVIDERS)}")
        base_url, key_var, default_model = PROVIDERS[self.provider]
        self.model = model or default_model
        self.key_no = key_no
        if key is None:
            found = keys_for(self.provider)
            key = found[0] if found else None
        self.key = key
        if not key:
            raise SystemExit(f"No {key_var} found. Paste it into autoqa_keys.py (or a .env file), "
                             "or use offline mode for the demo without an API key.")
        if self.provider == "anthropic":
            import anthropic
            self.client = anthropic.Anthropic(api_key=key, timeout=60, max_retries=0)
        else:
            from openai import OpenAI
            # A model on your own laptop (Ollama) can take minutes per reply, so give it longer
            wait = float(os.environ.get("AUTOQA_OLLAMA_TIMEOUT", "300")) if self.provider == "ollama" else 60
            self.client = OpenAI(base_url=base_url, api_key=key, timeout=wait, max_retries=0)

    def chat(self, system, messages, max_tokens, json_mode=False):
        try:
            return self._chat(system, messages, max_tokens, json_mode)
        except Exception as e:
            # A retired or unavailable model name: ask the provider which models exist and pick one
            if not _is_missing_model(e) or self.provider == "anthropic":
                raise
            new = self._discover_model()
            if not new or new == self.model:
                raise
            from . import events
            events.say("AutoQA", f"Model '{self.model}' is not available on {self.provider}; using '{new}' instead")
            self.model = new
            return self._chat(system, messages, max_tokens, json_mode)

    def _discover_model(self):
        try:
            ids = [m.id.split("/", 1)[1] if m.id.startswith("models/") else m.id for m in self.client.models.list()]
        except Exception:
            return None
        return pick_model(self.provider, ids)

    def _chat(self, system, messages, max_tokens, json_mode=False):
        if self.provider == "anthropic":
            r = self.client.messages.create(model=self.model, max_tokens=max_tokens, system=system,
                                            messages=messages)
            return "".join(b.text for b in r.content if b.type == "text")
        thinking = "gpt-oss" in self.model or self.model.startswith("gemini")
        extra = {"reasoning_effort": "low"} if getattr(self, "low_effort", True) and thinking else {}
        if json_mode and getattr(self, "json_ok", True):
            extra["response_format"] = {"type": "json_object"}      # the provider guarantees valid JSON
        if thinking:
            max_tokens = max(max_tokens, 1500)   # thinking models spend part of the budget before answering
                                                 # (kept small: free tiers count it against tokens per minute)
        try:
            r = self.client.chat.completions.create(
                model=self.model, max_tokens=max_tokens, temperature=0.2,
                messages=[{"role": "system", "content": system}] + messages, **extra)
        except Exception as e:
            text = str(e).lower()
            if getattr(e, "status_code", None) == 400 and "reason" in text and "reasoning_effort" in extra:
                self.low_effort = False          # this model does not take the option: retry without it
                return self._chat(system, messages, max_tokens, json_mode)
            if getattr(e, "status_code", None) == 400 and ("response_format" in text or "json" in text) \
                    and "response_format" in extra:
                self.json_ok = False             # no JSON mode here (or it rejected a reply): ask in words only
                return self._chat(system, messages, max_tokens, json_mode)
            raise
        choice = r.choices[0]
        content = choice.message.content or ""
        if getattr(choice, "finish_reason", "") == "length" and max_tokens < 8000 \
                and (not content.strip() or json_mode):
            return self._chat(system, messages, max_tokens * 2, json_mode)   # ran out of room while thinking
        return content

    def __str__(self):
        return f"{self.provider}/{self.model}" + (f" (key {self.key_no})" if self.key_no > 1 else "")


def _heartbeat(done, name):
    """Say something while a slow model call is in progress, so the run never looks frozen."""
    from . import events
    waited = 0
    for wait in (10, 20, 30):
        if done.wait(wait):
            return
        waited += wait
        events.say("AutoQA", f"Still waiting for {name} to answer ({waited}s)...")


def _is_rate_limit(e):
    text = str(e).lower()
    return getattr(e, "status_code", None) == 429 or "rate limit" in text or "quota" in text \
        or "resource_exhausted" in text or "too many requests" in text


def _retry_after(e):
    """Seconds the provider asked us to wait, from its header or its error message (Groq, Gemini, OpenAI)."""
    try:
        h = e.response.headers.get("retry-after")
        if h:
            return float(h) + 1
    except Exception:
        pass
    m = re.search(r"(?:try again in|retry in|retrydelay\W+)\s*([\d.]+)\s*(ms|s)?", str(e), re.I)
    if m:
        v = float(m.group(1))
        return (v / 1000 if (m.group(2) or "").lower() == "ms" else v) + 1
    return None


def _is_overload(e):
    """The provider's servers are busy or unreachable (not a quota problem)."""
    text = str(e).lower()
    name = type(e).__name__
    return getattr(e, "status_code", None) in (500, 502, 503, 504) or "overloaded" in text \
        or "unavailable" in text or "Timeout" in name or "Connection" in name


def _is_auth(e):
    return getattr(e, "status_code", None) in (401, 403) or "api key not valid" in str(e).lower()


def _is_missing_model(e):
    text = str(e).lower()
    return getattr(e, "status_code", None) == 404 or "not found" in text or "does not exist" in text \
        or "model_not_found" in text or "decommissioned" in text


SKIP = ("embed", "image", "tts", "audio", "live", "vision", "whisper", "guard", "orpheus", "transcribe",
        "speech", "aqa", "learnlm", "prompt-guard", "safeguard", "computer-use", "robotics")


def _version(model_id):
    nums = re.findall(r"\d+(?:\.\d+)?", model_id)
    return float(nums[0]) if nums else 0.0


def pick_model(provider, ids):
    """Choose a good general chat model from what the provider actually offers."""
    usable = [i for i in ids if not any(s in i.lower() for s in SKIP)]
    if provider == "gemini":
        flash = [i for i in usable if i.startswith("gemini") and "flash" in i and "lite" not in i]
        stable = [i for i in flash if "preview" not in i and "exp" not in i] or flash
        return max(stable, key=_version) if stable else None
    if provider == "groq":
        for want in ("openai/gpt-oss-120b", "qwen/qwen3.6-27b", "openai/gpt-oss-20b"):
            if want in usable:
                return want
        return usable[0] if usable else None
    return usable[0] if usable else None


HEALTH_FILE = PROJECT / ".autoqa" / "ai_health.json"


def _load_health():
    try:
        return json.loads(HEALTH_FILE.read_text())
    except Exception:
        return {}


def _save_health(h):
    try:
        HEALTH_FILE.parent.mkdir(parents=True, exist_ok=True)
        HEALTH_FILE.write_text(json.dumps(h, indent=1))
    except Exception:
        pass


def _recently_failing(h, name, window=3600):
    """True if this model's last result (in the past hour) was a failure."""
    r = h.get(name) or {}
    return r.get("last") == "fail" and time.time() - r.get("when", 0) < window


def gemini_alternatives(ids, current):
    """Other Gemini text models to try when one is busy: full flash models first, then flash-lite."""
    usable = [i for i in ids if i.startswith("gemini") and "flash" in i and i != current
              and not any(s in i.lower() for s in SKIP)]
    stable = sorted([i for i in usable if "preview" not in i and "exp" not in i], key=_version, reverse=True)
    rest = sorted([i for i in usable if i not in stable], key=_version, reverse=True)
    full = [i for i in stable if "lite" not in i] + [i for i in stable if "lite" in i]
    return full + rest


def _hname(b):
    return f"{getattr(b, 'provider', '?')}/{getattr(b, 'model', '?')}"


class LLM:
    def __init__(self, provider=None, model=None, fallback=None, fallback_model=None):
        """Builds the list of (provider, model, key) to try, in order.

        Default: every key of the main provider, then every key of the fallback provider.
        AUTOQA_CHAIN overrides the order, e.g. "gemini:gemini-3.8-flash, gemini:gemini-3.6-flash, groq".
        """
        primary = (provider or os.environ.get("AUTOQA_PROVIDER", "gemini")).lower()
        chain = os.environ.get("AUTOQA_CHAIN", "").strip()
        if chain and not provider:
            plan = []
            for item in [x.strip() for x in chain.split(",") if x.strip()]:
                p, _, m = item.partition(":")
                plan.append((p.strip().lower(), m.strip() or None))
        else:
            plan = [(primary, model or os.environ.get("AUTOQA_MODEL") or None)]
            fb = (fallback or os.environ.get("AUTOQA_FALLBACK_PROVIDER") or "").lower()
            if fb and fb != primary:
                plan.append((fb, fallback_model or os.environ.get("AUTOQA_FALLBACK_MODEL") or None))
        self.backends = []
        for p, m in plan:
            if p not in PROVIDERS:
                print(f"Skipping unknown provider '{p}' in your settings")
                continue
            for n, key in enumerate(keys_for(p), 1):
                self.backends.append(_Backend(p, m, key=key, key_no=n))
        if not self.backends:
            _Backend(primary, model)      # raises the friendly "No GEMINI_API_KEY found" message
        # models that failed recently (remembered from earlier runs) move to the end of the list
        self.health = _load_health()
        good = [b for b in self.backends if not _recently_failing(self.health, _hname(b))]
        self.backends = good + [b for b in self.backends if b not in good]
        self.active = 0
        self.cool_until = {}      # backend -> time it may be tried again (after 429 / 503)
        self.fails = {}           # backend -> failures in a row (makes its cool-down longer each time)
        self.broken = set()       # backends whose key was refused
        self.overload_streak = {} # provider -> overloaded answers in a row (503 / timeout)
        self.outage_pause = {}    # provider -> how long to pause it next time it is overloaded

    @property
    def provider(self):
        return self.backends[self.active].provider

    @property
    def model(self):
        return self.backends[self.active].model

    supports_json_mode = True

    def chat(self, system, messages, max_tokens=1500, json_mode=False):
        """Ask the AI. A rate limit (429) or an overloaded server (503) makes it move to the next
        key / model, or wait as long as the provider asks, and try again. Gives up only when every
        key is refused, or after AUTOQA_PATIENCE seconds (default 240)."""
        from . import events
        patience = float(os.environ.get("AUTOQA_PATIENCE", "240"))
        deadline, last = time.time() + patience, None
        while time.time() < deadline:
            b = self.backends[self.active]
            done = threading.Event()
            threading.Thread(target=_heartbeat, args=(done, str(b)), daemon=True).start()
            events.update(waiting={"model": str(b), "since": events.elapsed()})
            try:
                reply = b.chat(system, messages, max_tokens, **({"json_mode": True} if json_mode else {}))
                self.overload_streak[b.provider] = 0
                self.outage_pause[b.provider] = 60
                self._remember(b, True)
                return reply
            except Exception as e:
                last = e
                self._remember(b, False)
                if _is_auth(e):                       # a wrong key will not fix itself
                    self.broken.add(b)
                    events.say("AutoQA", f"{b}: the API key was refused ({str(e)[:100]})", "bad")
                    if len(self.broken) == len(self.backends):
                        raise RuntimeError(f"Every API key was refused. Check autoqa_keys.py. Last error: {e}")
                elif _is_overload(e):
                    # 503 / timeout = the provider's servers are busy. That hits every key and usually
                    # every model, so after two in a row pause the whole provider and use the fallback.
                    streak = self.overload_streak.get(b.provider, 0) + 1
                    self.overload_streak[b.provider] = streak
                    code = getattr(e, "status_code", None) or type(e).__name__
                    if streak >= 2:
                        pause = self.outage_pause.get(b.provider, 60)
                        self.outage_pause[b.provider] = min(pause * 2, 300)   # 60s, 120s, 240s, 300s
                        until = time.time() + pause
                        for x in self.backends:
                            if x.provider == b.provider:
                                self.cool_until[x] = max(self.cool_until.get(x, 0), until)
                        events.say("AutoQA", f"{b.provider} is overloaded right now ({code}); pausing all "
                                             f"{b.provider} keys and models for {pause:.0f}s", "bad")
                    else:
                        self.cool_until[b] = time.time() + 30
                        events.say("AutoQA", f"{b}: overloaded ({code}); trying another model", "bad")
                        self._add_gemini_models(b)
                else:
                    # 429 = this key + model used up its quota: the next key or model can still work
                    wait = _retry_after(e) or 20
                    self.cool_until[b] = time.time() + wait
                    events.say("AutoQA", f"{b}: rate limit, it asks to wait {wait:.0f}s", "bad")
                    self._add_gemini_models(b)
                nxt = self._best_backend()
                if nxt is None:
                    break
                if self.backends[nxt] is not b:
                    events.say("AutoQA", f"Switching to {self.backends[nxt]}")
                self.active = nxt
                pause = self.cool_until.get(self.backends[nxt], 0) - time.time()
                if pause > 0:                          # everything is cooling down: wait for the first one
                    pause = min(pause, max(1, deadline - time.time()))
                    events.say("AutoQA", f"All keys and models are busy; waiting {pause:.0f}s, then trying "
                                         f"{self.backends[nxt]} again")
                    time.sleep(pause)
            finally:
                done.set()
                events.update(waiting=None)
        raise RuntimeError(f"The AI providers kept failing for {patience:.0f}s. Last error: {last}")

    def _remember(self, b, ok):
        """Count failures in a row (for choosing) and remember the result across runs (for ordering)."""
        fails = self.__dict__.setdefault("fails", {})
        fails[b] = 0 if ok else fails.get(b, 0) + 1
        health = self.__dict__.get("health")
        if health is None:
            return
        name = _hname(b)
        r = health.setdefault(name, {"ok": 0, "fail": 0})
        r["ok" if ok else "fail"] += 1
        r["last"], r["when"] = ("ok" if ok else "fail"), time.time()
        _save_health(health)

    def _add_gemini_models(self, b):
        """Gemini limits are per model, so a busy model can often be replaced by another one on the same key."""
        if getattr(b, "provider", None) != "gemini" or getattr(b, "expanded", True) or os.environ.get("AUTOQA_AUTO_MODELS", "1") == "0":
            return
        b.expanded = True
        try:
            ids = [m.id.split("/", 1)[1] if m.id.startswith("models/") else m.id for m in b.client.models.list()]
        except Exception:
            return
        have = {(x.provider, x.model, x.key) for x in self.backends}
        pos = self.backends.index(b) + 1
        added = []
        options = gemini_alternatives(ids, b.model)
        health = self.__dict__.get("health") or {}
        options = [m for m in options if not _recently_failing(health, f"gemini/{m}")] + \
                  [m for m in options if _recently_failing(health, f"gemini/{m}")]
        for m in options[:3]:
            if ("gemini", m, b.key) in have:
                continue
            nb = _Backend("gemini", m, key=b.key, key_no=b.key_no)
            nb.expanded = True
            self.backends.insert(pos + len(added), nb)
            added.append(m)
        if added:
            from . import events
            events.say("AutoQA", f"Added other Gemini models for this key: {', '.join(added)}")

    def _best_backend(self):
        """Which key/model to use next.

        1. Keep the current one while it works.
        2. Otherwise the first free one of the MAIN provider, in list order: Groq key 1, 2, 3, then 1 again
           (a rate limit resets after a few seconds, so the keys take turns).
        3. If every main key is busy but one is free again within AUTOQA_WAIT_FOR_MAIN seconds (default 20),
           wait for it rather than switching to the fallback provider.
        4. Otherwise the first free fallback key/model; if nothing is free, the one that is free soonest.
        5. Ollama (on this laptop) only when every cloud option is busy for more than 90 seconds.
        """
        now = time.time()
        ok = [i for i, x in enumerate(self.backends) if x not in self.broken]
        if not ok:
            return None
        free = lambda i: self.cool_until.get(self.backends[i], 0) <= now
        fails = self.__dict__.get("fails", {})
        if self.active in ok and free(self.active) and fails.get(self.backends[self.active], 0) == 0:
            return self.active
        main = self.backends[ok[0]].provider
        mains = [i for i in ok if self.backends[i].provider == main]
        start = self.active + 1 if self.active in mains else 0        # take turns: the key after the current one
        rotation = [i for i in mains if i >= start] + [i for i in mains if i < start]
        ready = [i for i in rotation if free(i)]
        if ready:
            return ready[0]
        # a short wait for a main key that only failed once (a per-minute limit) beats switching provider;
        # a key that failed twice in a row (e.g. its daily quota is used up) is not worth waiting for
        waitable = [i for i in mains if fails.get(self.backends[i], 0) < 2]
        if waitable:
            soonest = min(waitable, key=lambda i: self.cool_until.get(self.backends[i], 0))
            if self.cool_until.get(self.backends[soonest], 0) - now <= float(os.environ.get("AUTOQA_WAIT_FOR_MAIN", "20")):
                return soonest
        # A model on this laptop (Ollama) can take minutes per reply, so it is the LAST resort: use it only
        # when every cloud key/model stays busy for longer than AUTOQA_LAST_RESORT_WAIT seconds (default 90)
        slow = lambda i: self.backends[i].provider == "ollama"
        others = [i for i in ok if i not in mains and free(i) and not slow(i)]
        if others:
            return others[0]
        cloud = [i for i in ok if not slow(i)]
        locals_ = [i for i in ok if slow(i) and free(i)]
        if cloud:
            soonest = min(cloud, key=lambda i: self.cool_until.get(self.backends[i], 0))
            wait = self.cool_until.get(self.backends[soonest], 0) - now
            if not locals_ or wait <= float(os.environ.get("AUTOQA_LAST_RESORT_WAIT", "90")):
                return soonest
        if locals_:
            return locals_[0]
        return min(ok, key=lambda i: self.cool_until.get(self.backends[i], 0))

    def try_models(self, provider="gemini"):
        """List every chat model the provider offers on your first key, and test each with a tiny request."""
        b = next((x for x in self.backends if x.provider == provider), None) or _Backend(provider)
        try:
            ids = [m.id.split("/", 1)[1] if m.id.startswith("models/") else m.id for m in b.client.models.list()]
        except Exception as e:
            return [{"model": f"{provider} model list", "ok": False, "seconds": 0, "error": f"{type(e).__name__}: {e}"}]
        if provider == "gemini":
            ids = [b.model] + [m for m in gemini_alternatives(ids, b.model)]
        else:
            ids = [i for i in ids if not any(s in i.lower() for s in SKIP)]
        out = []
        for m in ids[:12]:
            t = _Backend(provider, m, key=b.key)
            t0 = time.time()
            try:
                t._chat("Reply with the single word OK.", [{"role": "user", "content": "Say OK"}], 400)
                self._remember(t, True)
                out.append({"model": m, "ok": True, "seconds": round(time.time() - t0, 1)})
            except Exception as e:
                self._remember(t, False)
                out.append({"model": m, "ok": False, "seconds": round(time.time() - t0, 1),
                            "error": f"{type(e).__name__} {getattr(e, 'status_code', '')}".strip()})
        return out

    def check(self):
        """Send one tiny request to every configured provider. Returns a list of results."""
        out = []
        for b in self.backends:
            t0 = time.time()
            try:
                reply = b.chat("Reply with the single word OK.", [{"role": "user", "content": "Say OK"}], 400)
                self._remember(b, True)
                out.append({"model": str(b), "ok": True, "seconds": round(time.time() - t0, 1),
                            "reply": (reply or "").strip()[:40]})
            except Exception as e:
                self._remember(b, False)
                out.append({"model": str(b), "ok": False, "seconds": round(time.time() - t0, 1),
                            "error": f"{type(e).__name__}: {str(e)[:200]}"})
        return out

    def complete(self, system, user, max_tokens=4000):
        return self.chat(system, [{"role": "user", "content": user}], max_tokens)

    def complete_json(self, system, user, max_tokens=4000):
        return parse_json(self.complete(system, user, max_tokens))

    def __str__(self):
        names = [str(b) for b in self.backends]
        return names[0] + (f" (then {', '.join(names[1:])})" if len(names) > 1 else "")


def parse_json(text):
    """Pull the JSON object out of a model reply: plain, inside ```json fences, or with words around it."""
    text = text or ""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)        # some models show their thinking
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if m:
        try:
            return json.loads(m.group(1))
        except ValueError:
            pass
    decoder = json.JSONDecoder()
    found = []
    for i, ch in enumerate(text):
        if ch == "{":
            try:
                obj, _ = decoder.raw_decode(text[i:])
            except ValueError:
                continue
            if isinstance(obj, dict):
                if "action" in obj:
                    return obj                      # the agent's step: exactly what we want
                found.append(obj)
    if found:
        return max(found, key=lambda o: len(json.dumps(o)))
    raise ValueError("no JSON object in the reply")