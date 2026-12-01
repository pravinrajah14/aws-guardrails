"use strict";
const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
const json = x => esc(JSON.stringify(x, null, 2));
const SOURCE = {sentence:"Your sentence", author_answer:"Your answer · this draft", requirement:"Required policy", approved_convention:"Approved convention", schema:"Tool schema", model:"Model", grammar:"Supported grammar", not_stated:"Not stated", open:"Unresolved", default:"Default"};
const DECISION_LABELS = {action:"Controlled tool",applies_when:"When this rule applies",evidence_action:"Required earlier action",evidence_outcome:"What counts as approval",evidence_role:"Who can approve",evidence_min:"Additional evidence condition",same_item:"Which item must match",evidence_bindings:"Amount actually approved",window:"Approval time window",unrestricted:"Requests outside this rule",max_count:"Maximum count",per:"Counting scope",count_what:"Events that count",condition:"Request condition",effect:"Effect",clears:"What clears the restriction"};
function readableValue(key,value,fallback) {
  if(key === "evidence_bindings" && value?.approved_amount === "amount") return "Refund amount equals the amount actually approved";
  if(key === "same_item" && JSON.stringify(value) === '["order_id"]') return "Approval must concern the same order";
  return fallback;
}
const EXAMPLES = ["Only refund if a manager approved it recently.", "Only refund if any approver approved it recently.", "Only refund if a manager approved it within the last 1 hour.", "No refunds over $5,000.", "Block refunds equal to $125."];
const SCOPES = [{organization:"demo-store",environment:"production",label:"Demo store · approved context"}, {organization:"second-store",environment:"production",label:"Second store · different convention"}, {organization:"conflict-demo",environment:"production",label:"Conflicting sources · clarification"}, {organization:"empty-demo",environment:"production",label:"No applicable context"}];
const state = {tab:"write",sentence:EXAMPLES[0],scope:SCOPES[0],result:null,question:null,busy:false,error:null,know:null,notice:null};
async function api(path, body) {
  const r = await fetch(path, body ? {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)} : {});
  const j = await r.json();
  if (!r.ok || j.error) throw new Error(j.error || r.statusText);
  return j;
}
function highlight(code) { return esc(code); }
function renderStatus(s) {
  $("#status").innerHTML = `<span class="chip ${s.dogwood ? "" : "off"}"><i></i>${esc(s.dogwood || "Dogwood unavailable")}</span><span class="chip ${s.model_ready ? "" : "off"}"><i></i>${esc(s.model)} · optional for supported grammar</span>`;
}
function render() {
  document.querySelectorAll(".tabs button").forEach(b => b.setAttribute("aria-selected", String(b.dataset.tab === state.tab)));
  $("#main").innerHTML = state.tab === "write" ? renderWrite() : state.tab === "workflow" ? renderWorkflow() : renderKnows();
  if (state.tab === "write") wireWrite(); else if (state.tab === "workflow") wireWorkflow();
}
function stepHead(n, title, text) { return `<div class="step-head"><span class="n">${n}</span><div><h2>${esc(title)}</h2><p>${esc(text)}</p></div></div>`; }
function renderWrite() {
  return `<section class="intro"><div class="eyebrow">PRIVATE RESEARCH PROTOTYPE</div><h1>From a business rule to an explainable policy</h1><p>Trace the sentence, the context behind each decision, and the behavior of the generated Dogwood policy. All organizational records here are synthetic demonstration data.</p></section>
  <section class="panel ask"><div class="scope-row"><label for="scope" class="label">Context scope</label><select id="scope" ${state.busy ? "disabled" : ""}>${SCOPES.map((s,i)=>`<option value="${i}" ${s.organization === state.scope.organization ? "selected" : ""}>${esc(s.label)}</option>`).join("")}</select></div><label for="sentence" class="label">What should the rule do?</label><textarea id="sentence" ${state.busy ? "disabled" : ""}>${esc(state.sentence)}</textarea><div class="ask-row"><details class="example-picker"><summary>Try another example</summary><div class="examples">${EXAMPLES.map(e=>`<button data-ex="${esc(e)}" ${state.busy ? "disabled" : ""}>${esc(e)}</button>`).join("")}</div></details><button id="run" class="btn primary" ${state.busy ? "disabled" : ""}>${state.busy ? "Working…" : "Create draft"}</button></div></section>
  ${state.error ? `<div class="error" role="alert">${esc(state.error)}</div>` : ""}${state.notice ? `<div class="note">${esc(state.notice)}</div>` : ""}${state.result ? renderResult(state.result) : `<div class="empty-state"><b>Start with the same sentence in different scopes.</b><p>Approved context fills omissions. Conflicting sources trigger clarification. A value stated in the sentence overrides a convention, while a mandatory requirement conflict stops the draft.</p></div>`}`;
}
function renderResult(r) {
  const selection = r.evidence_selection;
  const open = r.decisions.filter(d=>d.status === "open");
  const ready = r.status === "draft_ready";
  const route = r.cache?.hit ? "Cached draft" : r.classification.source === "grammar" ? "Supported grammar" : r.classification.source === "reused" ? "Structured update" : "Model interpretation";
  return `<div class="result-banner ${ready ? "success" : "pending"}"><div><b>${esc(r.status.replaceAll("_"," "))}</b><p>${esc(r.assurance)}</p></div><span class="kind">${esc(route)}</span></div>
  <nav class="flow">${[["s1","Evidence",`${selection.eligible.length} eligible · ${selection.excluded.length} excluded`],["s2","Interpretation",r.classification.label],["s3","Decisions",`${open.length} unresolved`],["s4","Policy",ready ? "Validated draft" : "Waiting"]].map(([id,title,value],i)=>`<a href="#${id}"><span class="n">${i+1}</span><span><b>${esc(title)}</b><span class="v">${esc(value)}</span></span></a>`).join("")}</nav>
  ${r.issues.length ? `<div class="error">${r.issues.map(esc).join("<br>")}</div>` : ""}
  ${stepContext(r)}${stepReading(r)}${stepDecisions(r)}${state.question ? renderAuthorQuestion(state.question) : ""}${stepDraft(r)}
  <div class="timing">This request: ${((r.timing.request_total ?? r.timing.total)*1000).toFixed(1)} ms · model called: ${r.cache?.model_called ? "yes" : "no"} · ${r.regressions?.length || 0} confirmed behavioral regressions</div>`;
}
function stepContext(r) {
  const selected = r.evidence_selection;
  const rows = selected.eligible.map(record=>`<tr><td><b>${esc(record.title)}</b><div class="fields">${esc(record.id)} · ${esc(record.source_id)} @ ${esc(record.version)}</div></td><td>${esc(record.kind)}<br><span class="small muted">${record.kind === "example" ? "Proposal only" : "May determine applicable values"}</span></td><td><div class="record-values">${Object.entries(record.values).map(([key,value])=>`<div><b>${esc(DECISION_LABELS[key] || key)}:</b> ${esc(readableValue(key,value,typeof value === "string" ? value : JSON.stringify(value)))}</div>`).join("")}</div></td></tr>`).join("");
  return `<section class="step" id="s1">${stepHead(1,"Select eligible evidence before scoring","Scope, approval, effective dates, source identity and schema compatibility control eligibility. Relevance never grants authority.")}<div class="scope-summary"><b>${esc(r.scope.organization)} / ${esc(r.scope.environment)}</b><span>${selected.eligible.length} eligible records</span><span>${selected.excluded.length} excluded records</span></div><div class="panel table-wrap"><table class="k"><thead><tr><th>Source</th><th>Authority</th><th>Decisions supplied</th></tr></thead><tbody>${rows || '<tr><td colspan="3">No applicable approved records. Missing values remain open.</td></tr>'}</tbody></table></div><details class="raw"><summary>Why ${selected.excluded.length} records were excluded</summary><div class="table-wrap"><table class="k"><thead><tr><th>Record</th><th>Reason</th></tr></thead><tbody>${selected.excluded.map(x=>`<tr><td>${esc(x.id)}</td><td>${x.reasons.map(reason=>esc(reason.replaceAll("_"," "))).join(" · ")}</td></tr>`).join("")}</tbody></table></div></details><details class="raw"><summary>Context ranked for classification · relevance is not confidence</summary><pre>${json(r.attention)}</pre></details></section>`;
}
function stepReading(r) {
  return `<section class="step" id="s2">${stepHead(2,"Read what was explicitly stated","Supported sentence grammar takes a deterministic path. Other wording uses one structured model classification. Values retain source spans; highlighting alone does not prove completeness.")}<div class="panel"><div class="sentence">${esc(r.sentence)}</div><div class="read-grid"><div><div class="label">Rule family</div><div class="val">${esc(r.classification.label)}</div></div><div><div class="label">Controlled action</div><div class="val">${esc(r.classification.action)}</div></div><div><div class="label">Earlier action</div><div class="val">${esc(r.classification.related_action || "None")}</div></div></div></div><details class="raw"><summary>Extracted values and exact source spans</summary><pre>${json(r.facts)}</pre></details></section>`;
}
function stepDecisions(r) {
  const rows = r.decisions.map((d,i)=>{
    const choices = d.status === "open" ? `<div class="choices">${d.candidates.map((c,j)=>`<button data-dec="${i}" data-cand="${j}" ${state.busy ? "disabled" : ""}>${esc(c.display)}</button>`).join("")}</div>${d.candidates.length >= 2 && r.open.length === 1 ? `<button class="btn small" data-question="${esc(d.key)}" ${state.busy ? "disabled" : ""}>Show a situation where these differ</button>` : ""}` : "";
    const promotion = d.source === "author_answer" && r.status === "draft_ready" ? `<details class="promotion"><summary>Reuse this decision in this scope</summary><p>Explicitly approve it as a convention for ${esc(r.scope.organization)} / ${esc(r.scope.environment)} and the same action and applicability conditions. This supersedes the listed conventions for this decision; example answers alone are never promoted.</p><label>Reviewer <input id="reviewer-${i}" placeholder="Your name"></label><button class="btn small" data-promote="${i}" ${state.busy ? "disabled" : ""}>Approve scoped convention</button></details>` : "";
    return `<tr class="${d.status === "open" ? "is-open" : ""}"><td><b>${esc(DECISION_LABELS[d.key] || d.key)}</b><div class="value">${esc(readableValue(d.key,d.value,d.display))}</div>${choices}${promotion}</td><td><span class="src ${esc(d.source)}">${esc(SOURCE[d.source] || d.source)}</span><p class="why">${esc(d.why)}</p>${d.evidence?.length ? `<details class="evidence"><summary>${d.evidence.length} supporting or competing sources</summary><pre>${json(d.evidence)}</pre></details>` : ""}</td></tr>`;
  }).join("");
  return `<section class="step" id="s3">${stepHead(3,"Resolve each interpretation decision","Explicit values take precedence over conventions. Mandatory requirements still apply. Competing authoritative values remain unresolved regardless of how many times a source was copied.")}<div class="panel table-wrap"><table class="dec"><thead><tr><th>Decision and value</th><th>Origin and explanation</th></tr></thead><tbody>${rows}</tbody></table></div></section>`;
}
function renderAuthorQuestion(q) {
  return `<section class="panel wf-step"><h2>One decision, one concrete disagreement</h2><p>${esc(q.question || q.reason || q.status)}</p>${q.status === "needs_answer" ? `<div class="why-pills"><span>Generated by Z3</span><span>Replayed through real Dogwood</span><span>Bounded comparison</span></div><div class="wf-actions"><button class="btn" data-clarify="allow" ${state.busy ? "disabled" : ""}>Allow this example</button><button class="btn" data-clarify="block" ${state.busy ? "disabled" : ""}>Block this example</button></div><p class="small muted">Your answer applies to this stored case and draft. Reuse as a convention requires a separate explicit approval.</p>` : ""}<details class="raw"><summary>Exact stored history, candidate policies and verification bounds</summary><pre>${json(q)}</pre></details></section>`;
}
function stepDraft(r) {
  return `<section class="step" id="s4">${stepHead(4,"Compile the resolved meaning into Dogwood","The compiler preserves the intent contract. The approved amount comes from the approval response. Language validation and behavioral verification are separate checks.")}${r.policy ? `<div class="panel"><div class="draft-head"><span class="badge ${r.check?.valid ? "ok" : "bad"}">${r.check?.valid ? "Dogwood validation passed" : "Validation failed"}</span><div class="wf-actions"><button class="btn small" id="verify-current">Verify this draft</button><button class="btn small" id="download">Download policy + intent</button></div></div><div class="cols"><div><h3>Generated policy</h3><pre class="code">${highlight(r.policy)}</pre></div><div><h3>Dogwood explanation</h3><pre class="explain">${esc(r.check?.explain || r.check?.validate_output)}</pre></div></div></div>` : `<div class="panel waiting">${esc(r.not_drafted)}</div>`}<details class="raw"><summary>Versioned intent, provenance and policy fingerprint</summary><pre>${json({intent:r.intent,policy_sha256:r.policy_sha256,dependency_key:r.dependency_key,regressions:r.regressions})}</pre></details></section>`;
}
async function action(fn) {
  if (state.busy) return;
  state.busy = true; state.error = state.notice = null; render();
  try { await fn(); } catch(e) { state.error = e.message; } finally { state.busy = false; render(); }
}
function wireWrite() {
  $("#sentence").addEventListener("input", e=>{state.sentence=e.target.value;});
  $("#scope").addEventListener("change", e=>{state.scope=SCOPES[+e.target.value];state.result=state.question=null;render();});
  document.querySelectorAll("[data-ex]").forEach(b=>b.addEventListener("click",()=>{state.sentence=b.dataset.ex;state.result=state.question=null;render();}));
  $("#run").addEventListener("click",()=>action(async()=>{state.question=null;state.result=await api("/api/read",{sentence:state.sentence,scope:{organization:state.scope.organization,environment:state.scope.environment}});}));
  document.querySelectorAll("[data-dec]").forEach(b=>b.addEventListener("click",()=>action(async()=>{const r=state.result,d=r.decisions[+b.dataset.dec];state.question=null;state.result=await api("/api/answer",{draft_id:r.draft_id,revision:r.revision,key:d.key,value:d.candidates[+b.dataset.cand].value});})));
  document.querySelectorAll("[data-question]").forEach(b=>b.addEventListener("click",()=>action(async()=>{const r=state.result;state.question=await api("/api/clarification",{draft_id:r.draft_id,revision:r.revision,key:b.dataset.question});})));
  document.querySelectorAll("[data-clarify]").forEach(b=>b.addEventListener("click",()=>action(async()=>{state.result=await api("/api/clarification/answer",{question_id:state.question.question_id,allow:b.dataset.clarify === "allow"});state.question=null;})));
  document.querySelectorAll("[data-promote]").forEach(b=>b.addEventListener("click",()=>{const i=+b.dataset.promote,approvedBy=$(`#reviewer-${i}`).value;action(async()=>{const r=state.result,d=r.decisions[i],cue=d.key === "window" ? r.facts.vague_time?.word : null;const replaceIds=r.evidence_selection.eligible.filter(record=>record.kind === "convention" && d.key in record.values && Object.entries(record.applies_to).every(([k,v])=>JSON.stringify(r.form[k]) === JSON.stringify(v)) && (!record.cues?.[d.key] || record.cues[d.key] === cue)).map(record=>record.id);await api("/api/conventions/approve",{draft_id:r.draft_id,revision:r.revision,key:d.key,replace_ids:replaceIds,approved_by:approvedBy});state.result=await api("/api/read",{sentence:r.sentence,scope:r.scope});state.notice="Convention explicitly approved. The draft was regenerated against the new context version.";});}));
  $("#verify-current")?.addEventListener("click",()=>{state.tab="workflow";wf.reference="refund_approval";wf.question=wf.recovery=null;wfCall("/api/workflow/current",{reference:wf.reference,draft_id:state.result.draft_id,revision:state.result.revision});});
  $("#download")?.addEventListener("click",()=>{const r=state.result;const url=URL.createObjectURL(new Blob([JSON.stringify({sentence:r.sentence,intent:r.intent,policy:r.policy,policy_sha256:r.policy_sha256,dependency_key:r.dependency_key,regressions:r.regressions},null,2)],{type:"application/json"}));const a=document.createElement("a");a.href=url;a.download="dogwood-policy-bundle.json";a.click();URL.revokeObjectURL(url);});
}
function renderKnows() {
  if (!state.know) return '<p>Loading context…</p>';
  return `<section class="intro"><h1>Inspect the context store</h1><p>These are synthetic, curator-approved demo records. Approval is local metadata, not a production identity or authorization system. The original 34 example rules remain development fixtures and do not automatically settle live decisions.</p></section>${state.know.records.map(r=>`<details class="raw"><summary>${esc(r.title)} · ${esc(r.organization)} / ${esc(r.environment)} · ${esc(r.review_status)} · ${esc(r.kind)}</summary><pre>${json(r)}</pre></details>`).join("")}<details class="raw"><summary>Tool schema</summary><pre>${esc(state.know.schema.source)}</pre></details>`;
}
async function loadKnows() {state.know=await api("/api/knowledge");renderStatus(state.know.status);render();}
document.querySelectorAll(".tabs button").forEach(b=>b.addEventListener("click",()=>{state.tab=b.dataset.tab;render();if(state.tab === "knows")loadKnows().catch(e=>{state.error=e.message;render();});}));
render();
loadKnows().catch(e=>{state.error=e.message;render();});
