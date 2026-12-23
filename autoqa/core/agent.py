"""A small, provider-independent agent loop (ReAct style).

Each step the "brain" returns {"thought": ..., "action": <tool name>, "args": {...}}.
The loop runs the tool and hands the observation back, until the brain calls "finish"
or runs out of steps. Two kinds of brain plug in:

  LLMBrain        - any model from core/llm.py, prompted with the tool list (the real agent)
  ScriptedBrain   - a Python generator, used for the offline demo and for tests

Using plain JSON instead of each provider's native tool calling means the same agent
works with Gemini, Groq, OpenAI, Anthropic and local Ollama models.
"""
import json
import time
from dataclasses import dataclass, field
from typing import Callable

from . import events
from .llm import parse_json


@dataclass
class Tool:
    name: str
    description: str
    params: dict = field(default_factory=dict)   # name -> description
    fn: Callable = None


def act(thought, action, **args):
    """Helper for scripted brains."""
    return {"thought": thought, "action": action, "args": args}


def to_text(obs, limit=2000):
    text = obs if isinstance(obs, str) else json.dumps(obs, indent=1, default=str)
    return text if len(text) <= limit else text[:limit] + f"\n... (truncated, {len(text)} chars)"


class LLMBrain:
    FORMAT = """
Reply with ONE JSON object and nothing else:
{"thought": "your reasoning for this step, 1-3 sentences", "action": "<tool name>", "args": {...}}
Call one tool per reply. When you are done, use the action "finish" with the args it describes."""

    def __init__(self, llm, keep_full=2):
        self.llm = llm
        self.keep_full = keep_full

    def start(self, system, tools, task):
        listing = "\n".join(
            f"- {t.name}({', '.join(t.params)}): {t.description}"
            + "".join(f"\n    {p}: {d}" for p, d in t.params.items()) for t in tools)
        self.system = f"{system}\n\n## Tools\n{listing}\n{self.FORMAT}"
        self.messages = [{"role": "user", "content": task}]

    def decide(self, last_obs):
        if last_obs is not None:
            self.messages.append({"role": "user", "content": "Observation:\n" + to_text(last_obs)})
            self._compact()
        reply = ""
        for attempt in range(4):
            if getattr(self.llm, "supports_json_mode", False):
                reply = self.llm.chat(self.system, self.messages, 2000, json_mode=True)
            else:
                reply = self.llm.chat(self.system, self.messages, 2000)
            try:
                action = parse_json(reply)
                if "action" not in action and "tool" in action:          # a near miss: accept it
                    action["action"] = action.pop("tool")
                if "action" in action:
                    self.messages.append({"role": "assistant", "content": json.dumps(action)})
                    action.setdefault("args", action.pop("arguments", None) or action.pop("parameters", None) or {})
                    return action
            except (ValueError, json.JSONDecodeError):
                pass
            shown = (reply or "(empty reply)").strip().replace("\n", " ")[:160]
            events.say("AutoQA", f"The model's reply was not a valid step, asking again: {shown}", "bad")
            self.messages.append({"role": "assistant", "content": (reply or "(empty)")[:500]})
            self.messages.append({"role": "user", "content": "That was not one valid JSON object with an "
                                  "\"action\" key. " + self.FORMAT})
            time.sleep(0.5)
        self.messages = self.messages[:-8] if len(self.messages) > 9 else self.messages   # drop the failed tries
        return {"thought": "The model kept replying in the wrong format, so this agent stops here.",
                "action": "finish", "args": {"summary": "stopped: the model's replies could not be read"}}

    MAX_HISTORY = 14000          # characters (~3,500 tokens): keeps each request well under free-tier limits

    def _compact(self):
        """Shorten old steps so every request stays small (free AI tiers limit tokens per minute)."""
        obs_idx = [i for i, m in enumerate(self.messages) if m["content"].startswith("Observation:")]
        for i in obs_idx[:-self.keep_full]:
            if len(self.messages[i]["content"]) > 300:
                self.messages[i]["content"] = self.messages[i]["content"][:300] + "\n... (old observation shortened)"
        # Old replies can hold whole tests and patches: keep only their start
        said = [i for i, m in enumerate(self.messages) if m["role"] == "assistant"]
        for i in said[:-2]:
            if len(self.messages[i]["content"]) > 300:
                self.messages[i]["content"] = self.messages[i]["content"][:300] + " ...(shortened)"
        # Still too long: drop the oldest steps, but always keep the task (first message)
        while sum(len(m["content"]) for m in self.messages) > self.MAX_HISTORY and len(self.messages) > 6:
            del self.messages[1:3]


class ScriptedBrain:
    """Wraps a generator policy: `obs = yield act(...)`. The policy sees raw (structured) observations."""

    def __init__(self, policy_fn, *args, **kwargs):
        self.policy_fn, self.args, self.kwargs = policy_fn, args, kwargs

    def start(self, system, tools, task):
        self.gen = self.policy_fn(*self.args, **self.kwargs)
        self.started = False

    def decide(self, last_obs):
        try:
            if not self.started:
                self.started = True
                return next(self.gen)
            return self.gen.send(last_obs)
        except StopIteration:
            return {"thought": "Plan complete.", "action": "finish", "args": {"summary": "done"}}


class Agent:
    def __init__(self, name, system, tools, brain, max_steps=60, finish_doc="summary: what you did"):
        self.name = name
        self.system = system
        self.tools = {t.name: t for t in tools}
        self.tools["finish"] = Tool("finish", "Stop and report. " + finish_doc, {"summary": "short summary"})
        self.brain = brain
        self.max_steps = max_steps
        self.trace = []          # every step, for the report
        self.stop = False        # a tool can set this to end the run (e.g. an accepted fix)

    def run(self, task):
        self.brain.start(self.system, list(self.tools.values()), task)
        obs = None
        for step in range(1, self.max_steps + 1):
            decision = self.brain.decide(obs)
            name, args = decision.get("action"), decision.get("args") or {}
            thought = decision.get("thought", "")
            if thought:
                events.say(self.name, thought, kind="thought")
            if name == "finish":
                self.trace.append({"step": step, "thought": thought, "action": "finish", "args": args})
                return args
            tool = self.tools.get(name)
            if tool is None:
                obs = {"error": f"Unknown tool '{name}'. Available: {', '.join(self.tools)}"}
            else:
                events.say(self.name, f"{name}({_short_args(args)})", kind="action")
                try:
                    obs = tool.fn(**args)
                except TypeError as e:
                    obs = {"error": f"Bad arguments for {name}: {e}"}
                except Exception as e:  # tools must never crash the agent
                    obs = {"error": f"{type(e).__name__}: {e}"}
            self.trace.append({"step": step, "thought": thought, "action": name, "args": args,
                               "observation": to_text(obs, 1500)})
            summary = obs.get("summary") if isinstance(obs, dict) else None
            if summary:
                events.say(self.name, summary, kind="observation")
            if self.stop:
                return {"summary": "stopped by tool"}
        events.say(self.name, f"Step budget of {self.max_steps} used up", "bad")
        return {"summary": f"stopped after {self.max_steps} steps"}


def _short_args(args):
    parts = []
    for k, v in args.items():
        s = repr(v)
        parts.append(f"{k}={s if len(s) < 60 else s[:57] + '...'}")
    return ", ".join(parts)