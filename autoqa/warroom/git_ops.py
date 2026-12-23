"""--apply / --pr: commit each verified fix (patch + regression test) to a new branch, optionally open a PR."""
import subprocess

from ..core.events import say
from ..fixing.patching import replace_function


def apply_to_repo(target_root, findings, ts, open_pr, report_md):
    def git(*args, check=True):
        return subprocess.run(["git", "-C", str(target_root), *args], capture_output=True, text=True, check=check)

    if git("rev-parse", "--is-inside-work-tree", check=False).returncode != 0:
        say("AutoQA", "--apply needs the target to be a git repository (run `git init` and commit first).", "bad")
        return None
    branch = f"autoqa/fixes-{ts}"
    git("checkout", "-b", branch)
    ident = [] if git("config", "user.email", check=False).stdout.strip() else \
        ["-c", "user.name=AutoQA Agent", "-c", "user.email=autoqa@localhost"]
    for fd in findings:
        fx = fd.get("fix")
        if not fx:
            continue
        replace_function(target_root / fx["file"], fx["function"], fx["patched_function"])
        (target_root / fx["test_file"]).parent.mkdir(parents=True, exist_ok=True)
        (target_root / fx["test_file"]).write_text(fx["regression_test"].rstrip() + "\n")
        git("add", fx["file"], fx["test_file"])
        msg = (f"AutoQA {fd['id']}: fix {fx['function']}()\n\nRoot cause: {fx['root_cause']}\n"
               f"Fix: {fx['fix_summary']}\nFound by: {fd.get('found_by')} - {fd['description']}\n"
               f"Regression test: {fx['test_file']}\nVerified by the AutoQA Verifier.")
        git(*ident, "commit", "-m", msg)
    say("AutoQA", f"Committed verified fixes on branch {branch}")
    if open_pr:
        push = git("push", "-u", "origin", branch, check=False)
        if push.returncode != 0:
            say("AutoQA", f"git push failed: {push.stderr.strip()[:200]}", "bad")
            return branch
        pr = subprocess.run(["gh", "pr", "create", "--title", "AutoQA: verified bug fixes", "--body-file",
                             str(report_md)], cwd=target_root, capture_output=True, text=True)
        say("AutoQA", pr.stdout.strip() or pr.stderr.strip()[:300], "info" if pr.returncode == 0 else "bad")
    return branch
