"""Target app handling: config, sandbox copies, and starting the app server."""
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import requests

PACKAGE_PARENT = Path(__file__).resolve().parents[2]
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "logs", ".git", ".autoqa", ".pytest_cache", "eval")  # eval = answer key: agents never see it


@dataclass
class TargetConfig:
    root: Path
    name: str
    start: str
    test: str
    source_dirs: list
    env: dict = field(default_factory=dict)

    @classmethod
    def load(cls, root):
        root = Path(root).resolve()
        cfg_path = root / "autoqa.toml"
        if not cfg_path.exists():
            raise SystemExit(f"No autoqa.toml found in {root}")
        data = tomllib.loads(cfg_path.read_text())
        return cls(
            root=root,
            name=data.get("name", root.name),
            start=data["start"],
            test=data.get("test", "python -m pytest -q"),
            source_dirs=data.get("source_dirs", ["."]),
            env=data.get("env", {}),
        )

    def with_root(self, new_root):
        return TargetConfig(Path(new_root), self.name, self.start, self.test, self.source_dirs, self.env)

    def source_files(self):
        files = []
        for d in self.source_dirs:
            files += sorted((self.root / d).rglob("*.py"))
        return files


def copy_tree(src, dst=None):
    """Copy a project into a new (or given) directory and return its path."""
    dst = Path(dst) if dst else Path(tempfile.mkdtemp(prefix="autoqa-sandbox-"))
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=IGNORE)
    return dst


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _cmd(template, **kw):
    parts = shlex.split(template.format(**kw))
    if parts and parts[0] == "python":
        parts[0] = sys.executable
    return parts


class AppServer:
    """Starts the target app on a free port with its own log file."""

    def __init__(self, cfg: TargetConfig, log_file=None, coverage_file=None):
        self.cfg = cfg
        self.coverage_file = Path(coverage_file).resolve() if coverage_file else None
        self.port = _free_port()
        self.log_file = Path(log_file or cfg.root / "logs" / "app.log").resolve()
        self.url = f"http://127.0.0.1:{self.port}"
        self.proc = None

    def __enter__(self):
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        self.log_file.write_text("")
        env = dict(os.environ)
        for k, v in self.cfg.env.items():
            env[k] = str(v).format(port=self.port, log_file=self.log_file)
        cmd = _cmd(self.cfg.start, port=self.port, log_file=self.log_file)
        if self.coverage_file and len(cmd) > 2 and cmd[1] == "-m":
            # run the app under coverage so the Explorer can see which code it has reached
            src = []
            for d in self.cfg.source_dirs:
                src += ["--source", str((self.cfg.root / d).resolve())]
            cmd = [sys.executable, "-m", "autoqa.testing.covrun", "--data", str(self.coverage_file), *src, *cmd[1:]]
            env["PYTHONPATH"] = str(PACKAGE_PARENT) + os.pathsep + env.get("PYTHONPATH", "")
        # The app's own output goes to a file, never to a pipe: nobody reads a pipe while the app runs, and
        # once its small buffer is full (about 4 KB on Windows) the app freezes in the middle of a request.
        self.stderr_path = Path(str(self.log_file) + ".stderr.txt")
        self._stderr = open(self.stderr_path, "wb")
        self.proc = subprocess.Popen(
            cmd,
            cwd=self.cfg.root, env=env, stdout=subprocess.DEVNULL, stderr=self._stderr,
        )
        deadline = time.time() + 20
        while time.time() < deadline:
            if self.proc.poll() is not None:
                self._stderr.flush()
                raise RuntimeError("App failed to start:\n" + self.stderr_path.read_text(errors="replace")[-2000:])
            try:
                requests.get(self.url, timeout=1)
                return self
            except requests.ConnectionError:
                time.sleep(0.2)
        raise RuntimeError("App did not start within 20s")

    def dump_coverage(self):
        """Ask the app process to write its coverage data now. Returns the data file path or None."""
        if not self.coverage_file or not self.proc or self.proc.poll() is not None:
            return None
        request = Path(str(self.coverage_file) + ".request")
        request.write_text("dump")
        for _ in range(30):            # the app deletes the request file once the data is saved
            time.sleep(0.1)
            if not request.exists():
                break
        return self.coverage_file

    def __exit__(self, *exc):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if getattr(self, "_stderr", None):
            self._stderr.close()


def run_tests(cfg: TargetConfig, extra_args=(), timeout=120):
    """Run the target's test command. Returns (passed: bool, output: str)."""
    cmd = _cmd(cfg.test) + list(extra_args)
    try:
        p = subprocess.run(cmd, cwd=cfg.root, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"Tests timed out after {timeout}s"
    out = (p.stdout + p.stderr).strip()
    return p.returncode == 0, out[-4000:]