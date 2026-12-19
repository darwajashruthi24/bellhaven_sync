"""Local review app.  python -m bhsync.app  ->  http://127.0.0.1:5000

Nothing is written to the CRM except by the Approve button.
"""
from __future__ import annotations

import getpass
import os
import traceback

from flask import Flask, flash, redirect, render_template_string, request, url_for

from . import config, executor, store
from .crm import CRM

app = Flask(__name__)
app.secret_key = os.environ.get("BH_APP_SECRET", "local-review-only")
REVIEWER = os.environ.get("BH_REVIEWER") or getpass.getuser()

KIND_LABEL = {
    "update_fields": ("Field fix", "#2E5D50"), "reparent": ("Re-parent", "#7a4fb5"),
    "chow": ("CHOW (SOP)", "#b5532f"), "mark_duplicate": ("Duplicate", "#8a6d1a"),
    "create_account": ("New account", "#2f6db5"), "orphan_review": ("Not on website", "#6d6a5e"),
    "possible_match": ("Weak match", "#b52f2f"), "conflict": ("Conflict", "#b52f2f"),
}

PAGE = """
<!doctype html><html><head><meta charset="utf-8"><title>Bellhaven CRM review</title>
<style>
 body{font-family:system-ui,Segoe UI,Arial,sans-serif;margin:0;background:#f6f5f1;color:#222}
 header{background:#2E5D50;color:#fff;padding:12px 24px;display:flex;gap:24px;align-items:center;flex-wrap:wrap}
 header a{color:#fff;text-decoration:none;opacity:.8} header a.on{opacity:1;font-weight:600;border-bottom:2px solid #C9A227}
 header form{margin-left:auto}
 main{max-width:1150px;margin:0 auto;padding:20px}
 .card{background:#fff;border:1px solid #ddd8cc;border-radius:6px;padding:16px 18px;margin:0 0 16px}
 .badge{display:inline-block;color:#fff;font-size:12px;padding:2px 8px;border-radius:3px;margin-right:6px}
 .conf{font-size:12px;color:#555;border:1px solid #ccc;border-radius:3px;padding:1px 6px}
 h3{margin:6px 0} .summary{margin:6px 0 10px}
 table{border-collapse:collapse;width:100%;font-size:13px;margin:8px 0}
 th,td{border:1px solid #e3e0d6;padding:5px 8px;text-align:left;vertical-align:top} th{background:#faf8f2;width:130px}
 .ops{background:#1e1e1e;color:#d4d4d4;font-family:Consolas,monospace;font-size:12px;padding:10px;border-radius:4px;white-space:pre-wrap}
 .reasons li{font-size:13px;margin:2px 0}
 .actions{display:flex;gap:8px;align-items:center;margin-top:10px}
 .actions input[type=text]{flex:1;padding:6px}
 button{padding:7px 16px;border:0;border-radius:4px;cursor:pointer;font-weight:600}
 .approve{background:#2E7D32;color:#fff} .reject{background:#c62828;color:#fff} .neutral{background:#C9A227;color:#222}
 .flash{padding:10px 14px;border-radius:4px;margin-bottom:14px} .ok{background:#e6f4ea} .err{background:#fdecea}
 .muted{color:#777;font-size:12px} .diff{background:#fff3cd}
 .filters a{margin-right:10px;font-size:13px}
</style></head><body>
<header><strong>Bellhaven ⇄ CRM review</strong>
 {% for t,lbl in tabs %}<a class="{{'on' if t==tab}}" href="{{url_for('index',tab=t)}}">{{lbl}} ({{counts.get(t,0)}})</a>{% endfor %}
 <a class="{{'on' if tab=='report'}}" href="{{url_for('report')}}">Run report</a>
 <a href="{{crm_browser}}" target="_blank">CRM browser ↗</a>
 <form method="post" action="{{url_for('run_now')}}"><button class="neutral">Run pipeline now</button></form>
</header><main>
{% with msgs = get_flashed_messages(with_categories=true) %}{% for c,m in msgs %}<div class="flash {{c}}">{{m}}</div>{% endfor %}{% endwith %}
{{ body|safe }}
</main></body></html>
"""

CARD = """
<div class="filters">Filter: <a href="{{url_for('index',tab=tab)}}">all</a>
{% for k,(l,c) in kinds.items() %}<a href="{{url_for('index',tab=tab,kind=k)}}">{{l}}</a>{% endfor %}</div><br>
{% if not items %}<p>Nothing here.</p>{% endif %}
{% for p in items %}
<div class="card" id="p{{p.id}}">
 <span class="badge" style="background:{{kinds.get(p.kind,('',"#555"))[1]}}">{{kinds.get(p.kind,(p.kind,''))[0]}}</span>
 <span class="conf">confidence: {{p.confidence}}</span>
 <span class="muted">#{{p.id}} · {{p.fingerprint}} · queued {{p.created_at}}</span>
 <h3>{{p.title}}</h3>
 <div class="summary">{{p.summary}}</div>
 <table>
  <tr><th></th><th>Website{% if p.evidence.website %} (<a href="{{p.evidence.website.url}}" target="_blank">page ↗</a>){% endif %}</th>
   {% for c in p.evidence.crm %}<th>CRM <a href="{{crm_browser}}/{{c.account_id}}" target="_blank">{{c.account_id}} ↗</a></th>{% endfor %}</tr>
  {% for f in ['name','address','care','parent','status','administrator','phone','lifetime_revenue','outstanding_ar'] %}
  <tr><th>{{f}}</th>
   <td>{% if p.evidence.website %}{{ p.evidence.website.get('care_offerings' if f=='care' else f,'') }}{% else %}<em>not listed</em>{% endif %}</td>
   {% for c in p.evidence.crm %}<td>{{ c.get('care_type' if f=='care' else f,'') }}</td>{% endfor %}</tr>
  {% endfor %}
 </table>
 <ul class="reasons">{% for r in p.reasons %}<li>{{r}}</li>{% endfor %}</ul>
 <details {{'open' if tab=='pending'}}><summary class="muted">What will be written</summary><div class="ops">{{p.ops_text}}</div></details>
 {% if p.result %}<details open><summary class="muted">Result</summary><div class="ops">{{p.result_text}}</div></details>{% endif %}
 {% if p.status in ('approved','rejected') %}<p class="muted">{{p.status|upper}} by {{p.decided_by}} at {{p.decided_at}}{% if p.reviewer_comment %} — “{{p.reviewer_comment}}”{% endif %}</p>{% endif %}
 {% if p.status in ('pending','failed') %}
 <form class="actions" method="post" action="{{url_for('decide',pid=p.id)}}">
  <input type="text" name="comment" placeholder="Reviewer comment (optional)">
  <button class="approve" name="decision" value="approve">{{'Retry' if p.status=='failed' else 'Approve & write'}}</button>
  <button class="reject" name="decision" value="reject">Reject</button>
 </form>{% endif %}
</div>
{% endfor %}
"""

REPORT = """
{% if not run %}<p>No completed run yet. Click “Run pipeline now”.</p>{% else %}
<div class="card"><h3>Run #{{run.id}}</h3><p class="muted">{{run.started_at}} → {{run.finished_at}} ·
 {{run.n_locations}} website locations · {{run.n_accounts}} CRM accounts · {{run.n_new}} new proposals ·
 {{run.n_already_known}} already known (skipped) · {{run.n_stale}} marked stale</p>
<table><tr><th>Website location</th><th>Classification</th><th>CRM account</th><th>Matched by</th><th>Duplicates found</th></tr>
{% for r in run.report %}<tr><td>{{r.name}}</td><td>{{r.classification}}</td>
<td>{% if r.account_id %}<a href="{{crm_browser}}/{{r.account_id}}" target="_blank">{{r.account_id}}</a>{% endif %}</td>
<td>{{r.get('method','')}}</td><td>{{', '.join(r.get('duplicates',[]))}}</td></tr>{% endfor %}</table></div>{% endif %}
"""

TABS = [("pending", "Queue"), ("approved", "Approved"), ("rejected", "Rejected"), ("failed", "Failed"), ("stale", "Stale")]


def _con():
    return store.connect(config.DB_PATH)


def _counts(con):
    return {r[0]: r[1] for r in con.execute("SELECT status, COUNT(*) FROM proposals GROUP BY status")}


def _render(body, tab, con):
    return render_template_string(PAGE, body=body, tab=tab, tabs=TABS, counts=_counts(con),
                                  crm_browser=config.CRM_BROWSER)


def _fmt_ops(ops):
    lines = []
    for o in ops:
        if o["op"] == "create":
            lines.append(f'POST /accounts   (ref ${o["ref"]})')
        else:
            lines.append(f'PATCH /accounts/{o["account_id"]}')
            if o.get("expect"):
                lines.append(f'  guard: {o["expect"]}')
        for k, v in o.get("set", {}).items():
            lines.append(f"  {k} = {v!r}")
    return "\n".join(lines) or "(no write — informational)"


@app.route("/")
def index():
    con = _con()
    tab = request.args.get("tab", "pending")
    items = store.list_by_status(con, (tab,))
    if request.args.get("kind"):
        items = [p for p in items if p["kind"] == request.args["kind"]]
    import json as _j
    for p in items:
        p["ops_text"] = _fmt_ops(p["ops"])
        p["result_text"] = _j.dumps(p.get("result"), indent=2) if p.get("result") else ""
    body = render_template_string(CARD, items=items, tab=tab, kinds=KIND_LABEL, crm_browser=config.CRM_BROWSER)
    return _render(body, tab, con)


@app.route("/report")
def report():
    con = _con()
    body = render_template_string(REPORT, run=store.last_run(con), crm_browser=config.CRM_BROWSER)
    return _render(body, "report", con)


@app.post("/decide/<int:pid>")
def decide(pid):
    con = _con()
    p = store.get(con, pid)
    if not p or p["status"] not in ("pending", "failed"):
        flash(f"Proposal #{pid} is not open for decision.", "err")
        return redirect(url_for("index"))
    comment = request.form.get("comment", "").strip()
    if request.form.get("decision") == "reject":
        store.set_decision(con, pid, "rejected", REVIEWER, comment, p.get("result"))
        flash(f"Rejected #{pid}: {p['title']}. It will not be proposed again.", "ok")
        return redirect(url_for("index", tab=p["status"]))
    # A location is either a new account or the look-alike existing one, never both.
    exclusive = {"create_account": "possible_match", "possible_match": "create_account"}
    if p["kind"] in exclusive:
        clash = con.execute("SELECT id FROM proposals WHERE slug=? AND kind=? AND status='approved'",
                            (p["slug"], exclusive[p["kind"]])).fetchone()
        if clash:
            flash(f"Blocked: proposal #{clash['id']} for the same location is already approved.", "err")
            return redirect(url_for("index"))
    if not p["ops"]:
        flash("This item has no write action; reject it once handled manually.", "err")
        return redirect(url_for("index"))
    try:
        result = executor.apply(con, CRM(config.CRM_BASE, config.CRM_TOKEN), p)
        store.set_decision(con, pid, "approved", REVIEWER, comment, result)
        ids = ", ".join(s["account_id"] for s in result["steps"])
        flash(f"Approved #{pid} and wrote to CRM ({ids}).", "ok")
    except Exception as e:  # noqa: BLE001 - surface every failure to the reviewer
        latest = store.get(con, pid).get("result") or {}
        latest["error"] = str(e)
        latest["trace"] = traceback.format_exc()[-1500:]
        store.set_decision(con, pid, "failed", REVIEWER, comment, latest)
        flash(f"Write failed for #{pid}: {e}", "err")
    return redirect(url_for("index", tab=p["status"]))


@app.post("/run")
def run_now():
    from .pipeline import run
    try:
        s = run()
        flash(f"Run #{s['run_id']}: {s['new_in_queue']} new proposals, {s['already_known_skipped']} already "
              f"known (skipped), {s['stale']} stale.", "ok")
    except BaseException as e:  # SystemExit included
        flash(f"Pipeline failed: {e}", "err")
    return redirect(url_for("index"))


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)), debug=False)
