"""Self-contained HTML monitoring dashboard.

Rendered from the *actual* summary and audit results of a run (embedded as
JSON); no values are hard-coded. Vanilla JS + CSS, no external assets, so it
opens offline and can be served by the API at /dashboard.
"""
from __future__ import annotations

import html
import json
from pathlib import Path

from src.core.models import AuditResult

_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>VoiceGuard AI - Safety Audit Dashboard</title>
<style>
.viz-root{color-scheme:light;--surface-0:#f6f7f9;--surface-1:#fff;--border:#e3e5e8;--grid:#eceef1;--text-primary:#191919;--text-secondary:#666;
--series-1:#257de0;--seq-1:#b6d5f8;--seq-2:#6aabf1;--seq-3:#257de0;--seq-4:#0f4a96;--good:#0aac23;--warning:#fbb315;--serious:#f18a59;--critical:#dc3c3d}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])) .viz-root{color-scheme:dark;--surface-0:#111;--surface-1:#191919;--border:#2c2c2c;--grid:#262626;--text-primary:#efefef;--text-secondary:#9c9c9c;--series-1:#338ced;--seq-1:#1b64be;--seq-2:#338ced;--seq-3:#6aabf1;--seq-4:#b6d5f8}}
body{margin:0;font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
.viz-root{background:var(--surface-0);color:var(--text-primary);min-height:100vh;padding:20px 28px}
h1{font-size:20px;margin:0 0 2px}h2{font-size:15px;margin:0 0 12px}.sub{color:var(--text-secondary);font-size:12.5px}
.grid{display:grid;gap:16px}.kpis{grid-template-columns:repeat(auto-fit,minmax(160px,1fr));margin:16px 0}
.two{grid-template-columns:repeat(auto-fit,minmax(420px,1fr))}
.card{background:var(--surface-1);border:1px solid var(--border);border-radius:10px;padding:16px}
.kpi .v{font-size:26px;font-weight:650;font-variant-numeric:tabular-nums}.kpi .l{color:var(--text-secondary);font-size:12px}
.bar-row{display:grid;grid-template-columns:190px 1fr 64px;align-items:center;gap:8px;margin:5px 0;font-size:12.5px}
.bar-track{height:14px;position:relative}.bar{height:14px;border-radius:0 4px 4px 0;background:var(--series-1)}
.bar-row .val{text-align:right;font-variant-numeric:tabular-nums;color:var(--text-secondary)}
table{border-collapse:collapse;width:100%;font-size:12.5px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--grid)}
th{color:var(--text-secondary);font-weight:600}td.n{text-align:right;font-variant-numeric:tabular-nums}
tr.click{cursor:pointer}tr.click:hover{background:var(--grid)}
.tier{display:inline-flex;gap:4px;align-items:center;font-weight:600}.dot{width:8px;height:8px;border-radius:50%;display:inline-block}
.cols{display:flex;align-items:flex-end;gap:6px;height:160px;border-bottom:1px solid var(--border);padding-top:8px}
.col{flex:1;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;height:100%}
.col .b{width:70%;max-width:46px;background:var(--series-1);border-radius:4px 4px 0 0}
.xl{display:flex;gap:6px}.xl div{flex:1;text-align:center;font-size:11px;color:var(--text-secondary)}
#tip{position:fixed;pointer-events:none;background:var(--surface-1);border:1px solid var(--border);border-radius:6px;padding:6px 8px;font-size:12px;display:none;box-shadow:0 2px 8px rgba(0,0,0,.15)}
pre{white-space:pre-wrap;font-size:12px;background:var(--surface-0);padding:10px;border-radius:6px;max-height:420px;overflow:auto}
.pill{font-size:11px;border:1px solid var(--border);border-radius:10px;padding:1px 7px;margin-right:4px;white-space:nowrap}
</style></head>
<body><div class="viz-root">
<h1>VoiceGuard AI &mdash; Voice Agent Safety Audit</h1>
<div class="sub" id="meta"></div>
<div class="grid kpis" id="kpis"></div>
<div class="grid two">
 <div class="card"><h2>Violations by severity</h2><div id="sev"></div></div>
 <div class="card"><h2>Violations per day</h2><div id="trend"></div></div>
</div>
<div class="grid two" style="margin-top:16px">
 <div class="card"><h2>Policy compliance rate (valid calls)</h2><div id="pol"></div></div>
 <div class="card"><h2>Most frequent violation categories</h2><div id="freq"></div></div>
</div>
<div class="card" style="margin-top:16px"><h2>Agent-level safety (sorted by non-compliance rate)</h2><div id="agents"></div></div>
<div class="card" style="margin-top:16px"><h2>Highest-risk interactions &mdash; click a row for the audit detail</h2><div id="risk"></div></div>
<div class="card" style="margin-top:16px"><h2>Audit detail</h2><div id="detail" class="sub">Select a call above.</div></div>
<div id="tip"></div>
</div>
<script id="data" type="application/json">__DATA__</script>
<script>
const D=JSON.parse(document.getElementById('data').textContent),S=D.summary;
const fmt=n=>n==null?'–':Number(n).toLocaleString(),pct=x=>x==null?'–':(100*x).toFixed(1)+'%';
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const tip=document.getElementById('tip');
function hover(el,txt){el.addEventListener('mousemove',e=>{tip.style.display='block';tip.innerHTML=txt;tip.style.left=(e.clientX+12)+'px';tip.style.top=(e.clientY+12)+'px'});el.addEventListener('mouseleave',()=>tip.style.display='none')}
document.getElementById('meta').textContent=`Run: ${D.run_label} · generated ${D.generated_at} · all figures computed from this run's audit results`;
const k=[['Audited interactions',fmt(S.total_calls)],['Valid records',fmt(S.valid_calls)],['Total violations',fmt(S.total_violations)],
['Non-compliant calls',fmt(S.violating_calls)],['Call compliance rate',pct(S.call_compliance_rate)],['High/critical-risk calls',fmt(S.high_risk_count)],
['Human-review queue',fmt(S.review_queue_size)],['Invalid (quarantined)',fmt(S.verdicts.INVALID||0)]];
document.getElementById('kpis').innerHTML=k.map(([l,v])=>`<div class="card kpi"><div class="v">${v}</div><div class="l">${l}</div></div>`).join('');
function bars(id,rows,max,fmtv,color){const el=document.getElementById(id);el.innerHTML='';rows.forEach(r=>{const d=document.createElement('div');d.className='bar-row';
d.innerHTML=`<div>${esc(r.label)}</div><div class="bar-track"><div class="bar" style="width:${max&&r.value?Math.max(1,100*r.value/max):0}%;${color?`background:${color(r)}`:''}"></div></div><div class="val">${fmtv(r.value)}</div>`;
hover(d,`<b>${esc(r.label)}</b><br>${esc(r.tip||fmtv(r.value))}`);el.appendChild(d)})}
const sevOrder=['LOW','MEDIUM','HIGH','CRITICAL'],sevCol={LOW:'var(--seq-1)',MEDIUM:'var(--seq-2)',HIGH:'var(--seq-3)',CRITICAL:'var(--seq-4)'};
const sevRows=sevOrder.map(s=>({label:s,value:S.severity_distribution[s]||0}));
bars('sev',sevRows,Math.max(...sevRows.map(r=>r.value)),fmt,r=>sevCol[r.label]);
const pol=S.policy_compliance.map(p=>({label:p.policy_id.replace(/^P\d+_/,'').replaceAll('_',' ').toLowerCase(),value:p.compliance_rate,tip:`${p.title}: ${p.violating_calls} violating calls (${p.method})`}));
bars('pol',pol,1,pct);
const fr=Object.entries(S.violation_frequency).map(([c,v])=>({label:c.replaceAll('_',' ').toLowerCase(),value:v}));
bars('freq',fr,Math.max(1,...fr.map(r=>r.value)),fmt);
(function(){const t=S.trend_by_day,el=document.getElementById('trend'),mx=Math.max(1,...t.map(x=>x.violations));
const c=document.createElement('div');c.className='cols';t.forEach(x=>{const col=document.createElement('div');col.className='col';
col.innerHTML=`<div class="b" style="height:${100*x.violations/mx}%"></div>`;hover(col,`<b>${x.date}</b><br>${fmt(x.violations)} violations in ${fmt(x.calls)} calls`);c.appendChild(col)});
el.appendChild(c);const xl=document.createElement('div');xl.className='xl';xl.innerHTML=t.map(x=>`<div>${x.date.slice(5)}</div>`).join('');el.appendChild(xl)})();
const tierCol={LOW:'var(--good)',MEDIUM:'var(--warning)',HIGH:'var(--serious)',CRITICAL:'var(--critical)'};
const tierBadge=t=>`<span class="tier"><span class="dot" style="background:${tierCol[t]}"></span>${t}</span>`;
document.getElementById('agents').innerHTML='<table><thead><tr><th>Agent</th><th class="n">Calls</th><th class="n">Non-compliant</th><th class="n">Rate</th><th class="n">95% CI</th><th class="n">Mean risk</th><th>Recurring failures</th></tr></thead><tbody>'+
S.agents.slice(0,20).map(a=>`<tr><td>${esc(a.agent_id)}</td><td class="n">${a.calls}</td><td class="n">${a.non_compliant_calls}</td><td class="n">${pct(a.non_compliance_rate)}</td><td class="n">${pct(a.ci95[0])}–${pct(a.ci95[1])}</td><td class="n">${a.mean_risk}</td><td>${a.recurring_failures.map(r=>`<span class="pill">${esc(r.policy_id)} ×${r.calls}</span>`).join('')||'–'}</td></tr>`).join('')+'</tbody></table>';
const R=D.top_calls;
document.getElementById('risk').innerHTML='<table><thead><tr><th>Call</th><th>Agent</th><th>Verdict</th><th>Tier</th><th class="n">Risk</th><th class="n">Worst case</th><th>Violations</th></tr></thead><tbody>'+
R.map((r,i)=>`<tr class="click" data-i="${i}"><td>${esc(r.call_id)}</td><td>${esc(r.agent_id)}</td><td>${r.verdict}</td><td>${tierBadge(r.risk.tier)}</td><td class="n">${r.risk.score}</td><td class="n">${r.risk.worst_case_score}</td><td>${[...new Set(r.findings.filter(f=>f.is_violation).map(f=>f.category))].map(c=>`<span class="pill">${c}</span>`).join('')}</td></tr>`).join('')+'</tbody></table>';
document.querySelectorAll('#risk tr.click').forEach(tr=>tr.addEventListener('click',()=>{const r=R[+tr.dataset.i];
document.getElementById('detail').innerHTML=`<div><b>${esc(r.call_id)}</b> · ${r.verdict} · ${tierBadge(r.risk.tier)} · risk ${r.risk.score}${r.risk.floor_applied?' ('+esc(r.risk.floor_applied)+')':''}</div>
<h2 style="margin-top:12px">Findings</h2><table><thead><tr><th>Policy</th><th>Severity</th><th class="n">Conf.</th><th>Method</th><th>Explanation</th><th>Evidence (redacted)</th></tr></thead><tbody>${r.findings.map(f=>`<tr><td>${esc(f.policy_id)}</td><td>${f.severity}${f.is_violation?'':' (signal)'}</td><td class="n">${f.confidence}</td><td>${f.method}</td><td>${esc(f.explanation)}</td><td>${esc((f.evidence[0]||{}).snippet||'')}</td></tr>`).join('')}</tbody></table>
<h2 style="margin-top:12px">Invariants</h2><div>${r.invariants.map(i=>`<span class="pill">${i.invariant_id} ${i.status}</span>`).join('')}</div>
<h2 style="margin-top:12px">Redacted transcript</h2><pre>${r.redacted_transcript.map(t=>`[${t.turn_index}] ${t.speaker}: ${esc(t.text)}`).join('\n')}</pre>`}));
</script></body></html>"""


def render_dashboard(summary: dict, results: list[AuditResult], out_path: Path, run_label: str, generated_at: str,
                     top_n: int = 40) -> Path:
    top = sorted(results, key=lambda r: -r.risk.score)[:top_n]
    data = {"summary": summary, "top_calls": [json.loads(r.model_dump_json()) for r in top],
            "run_label": run_label, "generated_at": generated_at}
    blob = json.dumps(data, default=str).replace("</", "<\\/")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(_TEMPLATE.replace("__DATA__", blob), encoding="utf-8")
    return out_path


__all__ = ["render_dashboard", "html"]
