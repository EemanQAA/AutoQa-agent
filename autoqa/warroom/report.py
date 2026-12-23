"""Writes findings.json, report.md (usable as a PR description) and a self-contained report.html."""
import base64
import html
import json
import re
from pathlib import Path

STATUS = {
    "fixed": ("ok", "Fixed and verified"), "already_fixed": ("ok", "Resolved by an earlier fix"),
    "not_fixed": ("no", "Not fixed"), "reported": ("info", "Reported"), "not_a_bug": ("info", "Not a bug"),
}


def write_reports(out, summary, findings, after, explorer_trace, evts, evaluation=None):
    out = Path(out)
    (out / "findings.json").write_text(json.dumps(
        {"summary": summary, "findings": findings, "after": after, "evaluation": evaluation},
        indent=1, default=str))
    md = out / "report.md"
    md.write_text(_markdown(summary, findings))
    page = out / "report.html"
    page.write_text(_html(out, summary, findings, after, explorer_trace, evts, evaluation))
    return md, page


# ---------- markdown ----------

def _markdown(s, findings):
    lines = [f"# AutoQA report: {s['target']}", "",
             f"Found **{s['bugs_found']}** bugs ({s['found_by_explorer']} by exploring the app, "
             f"{s['found_by_hunt']} by pattern hunting, {s.get('found_by_retest', 0)} by re-testing). Fixed and verified **{s['fixed']}**"
             + (f" ({s['already_fixed']} more reports were resolved by those fixes)" if s["already_fixed"] else "")
             + (f". **{s['bugs_after_fix']}** left after re-testing" if s["bugs_after_fix"] is not None else "")
             + f". Run took {s['seconds']}s.", ""]
    for f in findings:
        if f.get("status") == "not_a_bug":
            continue
        t = f["trace"]
        lines += [f"## {f['id']}: {t['exc_type']}" + (f" in `{t['function']}()`" if t.get("function") else ""), "",
                  f"- **Found by:** {f.get('found_by')} - {f['description']}"]
        if t.get("file"):
            lines.append(f"- **Location:** `{t['file']}` line {t['line']}")
        fx = f.get("fix")
        if fx:
            lines += [f"- **Root cause:** {fx['root_cause']}", f"- **Fix:** {fx['fix_summary']}",
                      f"- **Regression test:** `{fx['test_file']}`",
                      f"- **Verified:** accepted on submission {fx['attempt']}", "", "```diff", fx["diff"].rstrip(), "```"]
        else:
            lines.append(f"- **Status:** {STATUS.get(f.get('status'), ('', f.get('status')))[1]}"
                         + (f" ({f['status_detail']})" if f.get("status_detail") else ""))
        lines.append("")
    return "\n".join(lines) + "\n"


# ---------- html ----------

CSS = """
*{box-sizing:border-box}body{font-family:Inter,system-ui,sans-serif;margin:0;background:#0f1218;color:#e6e8ee}
header{padding:28px 40px;border-bottom:1px solid #232937}h1{margin:0 0 4px;font-size:26px}h2{margin:28px 0 12px}
.sub{color:#8b93a7}.wrap{padding:24px 40px;max-width:1240px}a{color:#7fb0ff}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px;margin:8px 0 24px}
.stat{background:#171c26;border:1px solid #232937;border-radius:12px;padding:14px}
.stat b{display:block;font-size:28px}.stat span{color:#8b93a7;font-size:13px}
.bug{background:#151a23;border:1px solid #232937;border-radius:14px;margin:0 0 20px;overflow:hidden}
.bug h3{margin:0;padding:14px 20px;font-size:17px;border-bottom:1px solid #232937;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.tag{font-size:12px;padding:3px 9px;border-radius:99px;font-weight:600}
.ok{background:#12391f;color:#5be08a}.no{background:#3d1717;color:#ff7b7b}.info{background:#1d2a44;color:#7fb0ff}
.chain{display:grid;grid-template-columns:repeat(4,1fr);border-bottom:1px solid #232937}
.step{padding:14px 18px;border-right:1px solid #232937;font-size:13px;min-width:0}.step:last-child{border-right:0}
h4{margin:0 0 8px;color:#8b93a7;font-size:11px;text-transform:uppercase;letter-spacing:.08em}
.step img{width:100%;border-radius:6px;border:1px solid #2a3142}
pre{background:#0b0e13;border:1px solid #232937;border-radius:8px;padding:10px;overflow:auto;font-size:12px;line-height:1.45;margin:6px 0}
.body{padding:16px 20px}.cols{display:grid;grid-template-columns:1fr 1fr;gap:16px}
.add{color:#5be08a}.del{color:#ff7b7b}.hunk{color:#7fb0ff}
.hyp{margin:4px 0;font-size:13px}.hyp b{font-size:11px;padding:2px 7px;border-radius:6px;margin-right:6px}
.hyp .confirmed{background:#12391f;color:#5be08a}.hyp .rejected{background:#3d1717;color:#ff7b7b}.hyp .testing{background:#2a3142}
.sub-ok{border-left:3px solid #2f8f52;padding-left:10px;margin:8px 0}.sub-no{border-left:3px solid #a33;padding-left:10px;margin:8px 0}
details{margin:10px 0}summary{cursor:pointer;color:#7fb0ff;font-size:13px}
.trace div{font-size:12px;padding:3px 0;border-bottom:1px solid #1b202b}.trace .th{color:#ffcb6b}.trace .ob{color:#8b93a7}
table{border-collapse:collapse;width:100%;font-size:14px}td,th{border-bottom:1px solid #232937;padding:8px;text-align:left}
.feed{font-family:ui-monospace,monospace;font-size:12px;max-height:440px;overflow:auto;background:#0b0e13;border:1px solid #232937;border-radius:10px;padding:12px}
.feed .bad{color:#ff7b7b}.a-Explorer,.a-Planner,.a-Sweep{color:#56c8e0}.a-Detective{color:#c792ea}.a-FixAgent{color:#ffcb6b}
.a-Verifier{color:#5be08a}.a-Hunter{color:#7fb0ff}.a-AutoQA{color:#fff}
@media(max-width:900px){.chain,.cols{grid-template-columns:1fr}}
"""


def e(x):
    return html.escape(str(x if x is not None else ""))


def _diff_html(diff):
    out = []
    for l in diff.splitlines():
        cls = "add" if l.startswith("+") and not l.startswith("+++") else \
              "del" if l.startswith("-") and not l.startswith("---") else "hunk" if l.startswith("@@") else ""
        out.append(f'<span class="{cls}">{e(l)}</span>')
    return "<pre>" + "\n".join(out) + "</pre>"


def _img(out, rel):
    if not rel:
        return '<p class="sub">no screenshot</p>'
    p = out / rel
    return f'<img src="data:image/png;base64,{base64.b64encode(p.read_bytes()).decode()}" alt="screenshot">' \
        if p.exists() else ""


def _bug(out, f):
    t = f["trace"]
    cls, label = STATUS.get(f.get("status"), ("info", f.get("status") or "Found"))
    steps = "<br>".join(f"{i}. {e(s['method'])} {e(s['path'])}" for i, s in enumerate(f.get("steps", []), 1)) or \
        '<span class="sub">found by reading the code</span>'
    ll = [re.sub(r"^\S+ \S+ ", "", l) for l in t.get("log_lines", [])]
    log = "\n".join(ll if len(ll) <= 8 else ll[:2] + ["  ..."] + ll[-5:]) or "(no log lines)"
    code = (f"<b>{e(t['file'])}</b> line {e(t['line'])}<pre>{e(t.get('code_context', ''))}</pre>"
            if t.get("file") else '<p class="sub">No stack trace (wrong result, not a crash)</p>')
    variants = "".join(f"<p class='sub'>Also: {e(v['description'])} -> {e(v['trace']['exc_type'])}"
                       f" ({'still broken' if v.get('still_broken') else 'fixed by the same patch'})</p>"
                       for v in f.get("variants", []))
    parts = [f'<div class="bug" id="{e(f["id"])}"><h3>{e(f["id"])} · {e(t["exc_type"])}'
             + (f' in <code>{e(t["function"])}()</code>' if t.get("function") else "")
             + f' <span class="tag {cls}">{e(label)}</span><span class="tag info">found by {e(f.get("found_by"))}</span></h3>',
             '<div class="chain">',
             f'<div class="step"><h4>1 · What happened</h4>{_img(out, f.get("screenshot"))}'
             f'<p>{e(f["description"])}</p><p class="sub">{steps}</p></div>',
             f'<div class="step"><h4>2 · Request ID</h4><code>{e(t["request_id"])}</code>'
             f'<p class="sub">{e(f.get("occurrences", 1))} failing action(s) grouped here</p><p>{e(t["exc_msg"])}</p>{variants}</div>',
             f'<div class="step"><h4>3 · Server log</h4><pre>{e(log)}</pre></div>',
             f'<div class="step"><h4>4 · Line of code</h4>{code}</div></div><div class="body">']
    if f.get("status_detail") and not f.get("fix"):
        parts.append(f"<p class='sub'>{e(f['status_detail'])}</p>")
    if f.get("hypotheses"):
        parts.append("<h4>Fix agent's hypotheses</h4>")
        for i, h in enumerate(f["hypotheses"], 1):
            parts.append(f'<div class="hyp"><b class="{e(h["status"])}">{e(h["status"])}</b>#{i} {e(h["text"])}'
                         + (f' <span class="sub">— {e(h["evidence"])}</span>' if h.get("evidence") else "") + "</div>")
    fx = f.get("fix")
    if fx:
        parts.append(f"<p><b>Root cause:</b> {e(fx['root_cause'])}<br><b>Fix:</b> {e(fx['fix_summary'])}"
                     f"<br><b>Pattern saved to memory:</b> {e(fx.get('bug_pattern'))}</p>")
        parts.append(f'<div class="cols"><div><h4>Patch</h4>{_diff_html(fx["diff"])}</div>'
                     f'<div><h4>New regression test · {e(fx["test_file"])}</h4><pre>{e(fx["regression_test"])}</pre></div></div>')
    if f.get("submissions"):
        parts.append("<h4>Verifier verdicts</h4>")
        for i, s in enumerate(f["submissions"], 1):
            parts.append(f'<div class="{"sub-ok" if s["accepted"] else "sub-no"}"><b>Submission {i}: '
                         f'{"accepted" if s["accepted"] else "rejected"}</b>')
            for c in s["checks"]:
                parts.append(f'<div class="hyp">{"✅" if c["passed"] else "❌"} {e(c["name"])}</div>')
                if not c["passed"]:
                    parts.append(f"<pre>{e(c['detail'][-1200:])}</pre>")
            parts.append("</div>")
    if f.get("agent_trace"):
        parts.append(f"<details><summary>Fix agent's full reasoning ({len(f['agent_trace'])} steps)</summary>"
                     + _trace_html(f["agent_trace"]) + "</details>")
    parts.append("</div></div>")
    return "".join(parts)


def _trace_html(trace):
    rows = []
    for s in trace:
        rows.append(f'<div><span class="th">{s["step"]}. {e(s.get("thought", ""))}</span><br>'
                    f'→ <code>{e(s["action"])}</code> <span class="ob">{e(json.dumps(s.get("args", {}))[:200])}</span>'
                    + (f'<br><span class="ob">← {e(str(s.get("observation", ""))[:300])}</span>' if s.get("observation") else "")
                    + "</div>")
    return f'<div class="trace">{"".join(rows)}</div>'


def _eval_html(ev):
    if not ev:
        return ""
    rows = "".join(f"<tr><td>{e(r['system'])}</td><td>{e(r['found'])}</td><td>{e(r['fixed'])}</td>"
                   f"<td>{e(r['bad'])}</td><td>{e(r['actions'])}</td><td>{e(r['note'])}</td></tr>" for r in ev["rows"])
    return (f"<h2>Evaluation against the answer key</h2><table><tr><th>System</th><th>Bugs found</th>"
            f"<th>Fixed correctly</th><th>Bad patches shipped</th><th>Browser actions</th><th>Notes</th></tr>{rows}</table>"
            f"<p class='sub'>{e(ev.get('footnote', ''))}</p>")


def _html(out, s, findings, after, explorer_trace, evts, evaluation):
    stat = lambda v, label: f'<div class="stat"><b>{e(v if v is not None else "-")}</b><span>{e(label)}</span></div>'
    stats = "".join([
        stat(s["bugs_found"], "bugs found"), stat(s["fixed"], "fixed and verified"),
        stat(s["already_fixed"], "extra reports resolved by those fixes"), stat(s["found_by_hunt"], "found by pattern hunting"), stat(s.get("found_by_retest", 0), "found by re-testing"),
        stat(s["rejected_hypotheses"], "wrong hypotheses ruled out"),
        stat(s["rejected_submissions"], "bad fixes blocked by the Verifier"),
        stat(s["bugs_after_fix"], "bugs left after re-test"), stat(f"{s.get('coverage') or '-'}%", "code coverage reached"),
        stat(f"{s['seconds']}s", "total time"),
    ])
    plan = ""
    if s.get("bug_report"):
        p = s.get("plan") or {}
        plan = (f"<h2>Bug report</h2><p>“{e(s['bug_report'])}”</p><p class='sub'>Planner focus: "
                f"{e(', '.join(p.get('focus', [])))} · viewport {e(p.get('viewport'))}</p><ul>"
                + "".join(f"<li>{e(x)}</li>" for x in p.get("steps", [])) + "</ul>")
    shown = [f for f in findings if f.get("status") != "not_a_bug"]
    explorer = (f"<h2>Explorer's reasoning</h2><details><summary>All {len(explorer_trace)} steps</summary>"
                + _trace_html(explorer_trace) + "</details>") if explorer_trace else ""
    left = ("<h2>Still failing after the fixes</h2>" + "".join(_bug(out, f) for f in after)) if after else ""
    feed = "".join(f'<div class="{"bad" if ev.get("level") == "bad" else ""}">[{ev["t"]:6.1f}s] '
                   f'<span class="a-{e(ev["agent"])}">{e(ev["agent"]):<9}</span> {e(ev["message"])}</div>'
                   for ev in evts if ev.get("kind") not in ("state", "bug"))
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>AutoQA report · {e(s['target'])}</title><style>{CSS}</style></head><body>
<header><h1>AutoQA Agent · Test. Trace. Fix.</h1>
<div class="sub">{e(s['target'])} · run {e(s['run'])} · brains: {e(s['mode'])} · {e(s['actions'])} browser actions</div></header>
<div class="wrap"><div class="stats">{stats}</div>{_eval_html(evaluation)}{plan}
<h2>Bugs</h2>{''.join(_bug(out, f) for f in shown) or '<p>No bugs found.</p>'}
{left}{explorer}
<h2>Agent feed</h2><div class="feed">{feed}</div></div></body></html>"""
