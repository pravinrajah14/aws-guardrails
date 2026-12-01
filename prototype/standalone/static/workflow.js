"use strict";
const wf = { catalog: null, loading: false, reference: "refund_approval", mutation: "window", busy: false, report: null, question: null, recovery: null, error: null, mode: "approve" };
const pretty = (x) => esc(JSON.stringify(x, null, 2));
const outcome = (x) => x ? "ALLOW" : "BLOCK";
const names = { none: "Correct draft", window: "Wrong approval window", wrong_order: "Approval for any order", wrong_role: "Any approver role", request_only: "Asking counts as approval", amount_not_bound: "Approval amount ignored", multiple: "Three planted errors", count_completed: "Count completions instead of attempts", too_many: "Allow too many attempts", wrong_scope: "Count per customer", short_window: "Count over a shorter window", boundary: "Wrong threshold boundary", inverted: "Reverse the rule" };
function renderWorkflow() {
  const refs = wf.catalog?.references || [];
  const ref = refs.find(r => r.key === wf.reference);
  const report = wf.report;
  return `<section class="intro"><h1>Verify, repair, then recover from a denial</h1>
    <p>Follow a draft through a solver counterexample, a reference-backed correction, and a guarded task retry. These references and tool responses are synthetic local fixtures.</p></section>
    <section class="panel wf-controls">
      <div><label class="label" for="wf-ref">Required meaning · synthetic reference</label><select id="wf-ref">${refs.map(r => `<option value="${esc(r.key)}" ${r.key === wf.reference ? "selected" : ""}>${esc(r.label)}</option>`).join("")}</select></div>
      <div><label class="label" for="wf-mutation">Start with this draft</label><select id="wf-mutation">${(ref?.mutations || []).map(m => `<option value="${esc(m)}" ${m === wf.mutation ? "selected" : ""}>${esc(names[m] || m)}</option>`).join("")}</select></div>
      <div class="wf-actions"><button class="btn primary" id="wf-run" ${wf.busy || !ref ? "disabled" : ""}>${wf.busy ? "Working…" : "Verify and repair"}</button>
      <button class="btn" id="wf-question" ${wf.busy || !ref || wf.mutation === "none" ? "disabled" : ""}>Explore an unresolved meaning</button>
      <button class="btn" id="wf-current" ${wf.busy || !state.result?.draft_id || !ref ? "disabled" : ""}>Compare my draft with this reference</button></div>
      <p class="small muted">The planted draft makes failures easy to trace. Comparing your draft uses the exact versioned authoring artifact; explicit requirements that conflict with the selected reference block automatic repair.</p>
    </section>
    ${wf.error ? `<div class="error">${esc(wf.error)}</div>` : ""}
    <div class="note"><b>Verification scope</b> · Six past events · one principal · 48-hour history · policy windows up to 24 hours · whole-unit refund amounts from 0 to 1,000,000. A bounded model result plus sampled interpreter checks does not establish unrestricted intent correctness.</div>
    ${wf.question ? renderQuestion(wf.question) : ""}
    ${report ? renderVerification(report) : ""}
    ${report?.status === "checks_passed_in_scope" && report.reference?.id === "demo-refund-approval-v1" ? renderRecovery() : ""}`;
}
function renderVerification(r) {
  const steps = (r.steps || []).map((s, i) => {
    if (s.kind === "repair") return `<div class="panel wf-step"><h3>${i + 1}. Repair from the reference</h3><p>${esc(s.reason)}</p>
      ${(s.changes || []).map(c => `<div class="wf-change"><b>${esc(c.field)}</b><code>${pretty(c.before)} → ${pretty(c.after)}</code></div>`).join("")}
      ${s.recompile ? "<p>Recompile the declared intent to replace the mismatched or invalid policy text.</p>" : ""}</div>`;
    const v = s.result;
    return `<div class="panel wf-step"><h3>${i + 1}. ${esc(v.status)}</h3>${v.reason ? `<p>${esc(v.reason)}</p>` : ""}
      ${v.status === "disagreement" ? `<p>${esc(v.question)}</p><div class="wf-verdicts"><span>Draft: <b>${outcome(v.left_allow)}</b></span><span>Reference: <b>${outcome(v.right_allow)}</b></span></div><p class="small">Z3 generated this history; both decisions were confirmed on Dogwood.</p><details><summary>Counterexample history</summary><pre>${pretty(v.case)}</pre></details>` : ""}
      ${v.conformance ? `<p>${v.conformance.checked} interpreter samples matched the structured model. The structured forms agree within the stated solver scope.</p>` : ""}
      <details><summary>Full check result</summary><pre>${pretty(v)}</pre></details></div>`;
  }).join("");
  return `<section class="step"><div class="step-head"><span class="n">1</span><div><h2>${r.status === "checks_passed_in_scope" ? "Checks passed within scope" : esc(r.status)}</h2><p>${esc(r.reason || "The authority is the selected synthetic reference, independently specified from the draft.")}</p></div></div>
    ${r.conflicts ? `<div class="error">${pretty(r.conflicts)}</div>` : ""}
    <div class="wf-steps">${steps}</div>
    ${(r.regressions || []).length ? `<div class="note"><b>${r.regressions.length} counterexample regression saved</b> · ${r.regressions.every(x => x.passed) ? "Repaired policy matches every saved expected answer." : "A regression still fails."} Raw feedback is not promoted to approved context.</div>` : ""}
    ${r.policy ? `<details class="raw"><summary>Final policy</summary><pre class="code">${highlight(r.policy)}</pre></details>` : ""}
    <details class="raw"><summary>Structured report and audit identifier</summary><pre>${pretty(r)}</pre></details></section>`;
}
function renderQuestion(q) {
  return `<section class="step"><h2>Clarification exercise</h2><div class="panel wf-step"><p>${esc(q.question || q.reason || q.status)}</p>
    ${q.status === "needs_answer" ? `<p class="small">This exercise treats the two meanings as unapproved alternatives. The normal repair path uses the selected reference and asks no question. The solver finds a disagreement; it cannot decide your intent.</p><button class="btn" data-answer="allow" ${wf.busy ? "disabled" : ""}>Allow this example</button> <button class="btn" data-answer="block" ${wf.busy ? "disabled" : ""}>Block this example</button>` : `<p>${esc(q.status)} · ${esc(q.scope_of_answer || "")}</p>`}
    <details><summary>Question evidence</summary><pre>${pretty(q)}</pre></details></div></section>`;
}
function renderRecovery() {
  const r = wf.recovery;
  return `<section class="step"><div class="step-head"><span class="n">2</span><div><h2>Help the agent complete the refund</h2><p>The policy stays fixed. A deterministic planner asks the fake approval service, then retries the same order and amount. Every proposed tool call goes through Dogwood.</p></div></div>
    <div class="panel wf-step"><label class="label" for="wf-mode">Fake external approval response</label><select id="wf-mode">${["approve", "deny", "wrong_amount", "wrong_role"].map(m => `<option value="${m}" ${wf.mode === m ? "selected" : ""}>${esc(m.replaceAll("_", " "))}</option>`).join("")}</select>
      <button class="btn primary" id="wf-recover" ${wf.busy ? "disabled" : ""}>Run guarded task</button><p class="small">This is a local fake store and planner, not a live LLM agent or a real manager. An external refusal stops the workflow.</p></div>
    ${r ? `<div class="note"><b>${esc(r.status)}</b> · ${r.store.length} refund records · policy ${r.policy_unchanged ? "unchanged" : "changed"}</div><div class="panel wf-step">${r.steps.map((s, i) => `<div class="wf-event"><b>${i + 1}. ${esc(s.tool || s.kind)}</b>
      ${s.tool ? `<span class="badge ${s.allow ? "ok" : "bad"}">${outcome(s.allow)}</span><code>${pretty(s.arguments)}</code>` : s.kind === "guidance" ? `<p>${esc(s.instruction)}</p><p>${esc(s.reasons.join("; "))}</p>` : `<pre>${pretty(s)}</pre>`}</div>`).join("")}
      <details><summary>Final fake-store state and full run</summary><pre>${pretty(r)}</pre></details></div>` : ""}</section>`;
}
async function wfCall(path, body, target = "report") {
  if (wf.busy) return;
  wf.busy = true; wf.error = null; render();
  try { wf[target] = await api(path, body); }
  catch (e) { wf.error = e.message; }
  finally { wf.busy = false; render(); }
}
function wireWorkflow() {
  if (!wf.catalog && !wf.loading) {
    wf.loading = true;
    api("/api/workflow/catalog").then(c => { wf.catalog = c; }).catch(e => { wf.error = e.message; }).finally(() => { wf.loading = false; if (state.tab === "workflow") render(); });
  }
  $("#wf-ref")?.addEventListener("change", e => { wf.reference = e.target.value; wf.mutation = wf.catalog.references.find(r => r.key === wf.reference).mutations[1] || "none"; wf.report = wf.question = wf.recovery = null; render(); });
  $("#wf-mutation")?.addEventListener("change", e => { wf.mutation = e.target.value; wf.report = wf.question = wf.recovery = null; render(); });
  $("#wf-mode")?.addEventListener("change", e => { wf.mode = e.target.value; wf.recovery = null; });
  $("#wf-run")?.addEventListener("click", () => { wf.question = wf.recovery = null; wfCall("/api/workflow/run", { reference: wf.reference, mutation: wf.mutation }); });
  $("#wf-current")?.addEventListener("click", () => { wf.question = wf.recovery = null; wfCall("/api/workflow/current", { reference: wf.reference, draft_id: state.result.draft_id, revision: state.result.revision }); });
  $("#wf-question")?.addEventListener("click", () => wfCall("/api/workflow/question", { reference: wf.reference, mutation: wf.mutation }, "question"));
  document.querySelectorAll("[data-answer]").forEach(b => b.addEventListener("click", () => wfCall("/api/workflow/question", { reference: wf.reference, mutation: wf.mutation, question_id: wf.question.question_id, answer: b.dataset.answer === "allow" }, "question")));
  $("#wf-recover")?.addEventListener("click", () => wfCall("/api/workflow/recover", { run_id: wf.report.run_id, mode: wf.mode }, "recovery"));
}
