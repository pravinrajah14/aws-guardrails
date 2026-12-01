"use strict";
const state = {
  catalog: null,
  request: null,
  profile: "approval",
  suite: "approval",
  jobs: [],
  job: null,
  error: null,
  posting: false,
  poll: null,
  scripted: false,
  guidance: true,
};
const $ = (selector) => document.querySelector(selector);
const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (char) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        char
      ],
  );
const pretty = (value) => JSON.stringify(value, null, 2);
const labels = {
  verified: "Verified within saved bounds",
  needs_confirmation: "Confirm interpretation",
  unsupported: "Outside supported scope",
  needs_clarification: "Needs clarification",
  needs_review: "Review required",
  repair_budget_exhausted: "Repair budget exhausted",
  passed: "All configured checks passed",
  component_checks_passed: "Component checks passed · agent not verified",
  failed_or_incomplete: "Failed or incomplete",
};
async function api(path, body) {
  const response = await fetch(
    path,
    body
      ? {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }
      : {},
  );
  const value = await response.json();
  if (!response.ok || value.error)
    throw new Error(value.error || response.statusText);
  return value;
}
function raw(title, value) {
  return `<details><summary>${esc(title)}</summary><pre>${esc(pretty(value))}</pre></details>`;
}
function badge(status) {
  const tone = ["verified", "passed"].includes(status)
    ? "good"
    : [
          "needs_confirmation",
          "unsupported",
          "needs_clarification",
          "needs_review",
          "component_checks_passed",
        ].includes(status)
      ? "review"
      : [
            "failed_or_incomplete",
            "failed",
            "repair_budget_exhausted",
            "interrupted",
          ].includes(status)
        ? "bad"
        : "";
  return `<span class="badge ${tone}">${esc(labels[status] || status)}</span>`;
}
function busy() {
  return state.posting || ["queued", "running"].includes(state.job?.state);
}
function sidebar() {
  const request = state.request;
  return `<aside class="sidebar"><div class="eyebrow">Policy authoring</div><h2>Start with your rule</h2><label class="field" for="profile">Approved context</label><select id="profile" ${busy() ? "disabled" : ""}>${state.catalog.profiles.map((profile) => `<option value="${esc(profile.id)}" ${profile.id === state.profile ? "selected" : ""}>${esc(profile.label)}</option>`).join("")}</select><label class="field" for="sentence">What should the agent be allowed to do?</label><textarea id="sentence" ${busy() ? "disabled" : ""}>${esc(request.sentence)}</textarea><p class="composer-note">The engine uses approved context to resolve missing details. It keeps your sentence, each source, and every repair so you can trace the result.</p><details><summary>Inspect or edit the context</summary><label class="field" for="organization">Organization</label><input id="organization" value="${esc(request.scope.organization)}"><label class="field" for="environment">Environment</label><input id="environment" value="${esc(request.scope.environment)}"><label class="field" for="asof">Evaluate context as of (ISO time)</label><input id="asof" value="${esc(request.as_of)}"><label class="field" for="sources">Approved source records · JSON</label><textarea id="sources" class="code">${esc(pretty(request.sources))}</textarea><p class="hint">Approval here is local metadata. It does not authenticate a real organization or approver.</p></details><button class="primary wide" id="create" ${busy() ? "disabled" : ""}>${busy() ? "Working…" : "Create & verify policy"}</button><button class="secondary wide" id="new" ${busy() ? "disabled" : ""}>New run · keep this rule</button><div class="history"><div class="eyebrow">Recent runs</div>${
    state.jobs.length
      ? state.jobs
          .slice(0, 12)
          .map(
            (job) =>
              `<button data-job="${esc(job.id)}"><strong>${esc(String(job.sentence ?? "Invalid saved rule").slice(0, 85))}</strong><span>${job.kind === "test" ? "Execution" : "Creation"} · ${esc(labels[job.result?.status] || job.state)}</span></button>`,
          )
          .join("")
      : "<p class='hint'>Your saved runs will appear here.</p>"
  }</div></aside>`;
}
function formCards(form, requirements) {
  if (!form) return "";
  const fields = [];
  if (form.rule_type === "single_condition")
    fields.push([
      "Decision",
      `${form.effect === "block" ? "Block when" : "Allow only when"} amount ${form.condition.op} ${form.condition.value}`,
      "condition",
    ]);
  if (form.rule_type === "prerequisite") {
    fields.push(
      [
        "Approval",
        form.evidence_outcome === "outcome"
          ? "A successful approval response"
          : "An approval request",
        "evidence_outcome",
      ],
      [
        "Who can approve",
        form.evidence_role || "Any approver",
        "evidence_role",
      ],
      ["How recent", form.window, "window"],
      [
        "Order relation",
        form.same_item.includes("order_id")
          ? "Same order as the refund"
          : "No order binding",
        "same_item",
      ],
      [
        "Approved amount",
        form.evidence_bindings?.approved_amount
          ? "Actual approved amount equals the refund amount"
          : "No amount binding",
        "evidence_bindings",
      ],
    );
  }
  if (form.rule_type === "limit")
    fields.push(
      ["Maximum", `${form.max_count} ${form.count_what}`, "max_count"],
      ["Window", form.window, "window"],
      ["Counting scope", form.per, "per"],
    );
  return `<div class="grid">${fields
    .map(([name, value, key]) => {
      const sources = requirements?.provenance?.[key] || [];
      return `<div class="decision"><b>${esc(name)}</b><span>${esc(value)}</span><small>${esc([...new Set(sources.map((source) => (["public_sentence", "proposed_sentence_extraction"].includes(source.kind) ? "Sentence extraction" : source.kind === "independent_literal_fact" ? "Parsed from sentence" : source.kind === "approved_source" ? `Approved source: ${source.id}` : source.kind === "explicit_local_author_confirmation" ? "Author confirmed" : "Declared framework default")))].join(" · "))}</small></div>`;
    })
    .join("")}</div>`;
}
function evidence(details) {
  const requirements =
    details["proposal/proposal.json"]?.review ||
    details["proposal.json"]?.review ||
    details["requirements.json"];
  if (!requirements) return "";
  const selection = requirements.selection || {};
  return `<section class="section"><div class="section-title"><h2>Why this interpretation?</h2><small>Evidence and provenance</small></div><p class="hint">Source eligibility and authority determine which values can be used. Relevance weights are explanations, not probabilities of correctness.</p>${(selection.eligible || []).map((source) => `<details class="panel"><summary>${esc(source.title || source.id)} · ${esc(source.kind)} · version ${esc(source.version)}</summary>${raw("Source fields and declared approval", source)}</details>`).join("")}${!(selection.eligible || []).length ? "<p class='hint'>No source supplied a missing value. Explicit sentence fields can still be resolved.</p>" : ""}${(selection.excluded || []).length ? raw("Excluded sources and reasons", selection.excluded) : ""}${raw("Every field and its source", requirements.provenance)}${requirements.literal_resolutions ? raw("Literal slot checks: original model value and parsed value", requirements.literal_resolutions) : ""}${requirements.context_resolutions?.length ? raw("Model unknowns resolved by approved context", requirements.context_resolutions) : ""}${details["proposal/prompt.json"] ? raw("Drafting strategy and exact model instructions", details["proposal/prompt.json"]) : ""}${details["draft.json"] ? raw("Original draft: extraction, context rankings, evidence weights and decisions", details["draft.json"]) : ""}</section>`;
}
function confirmation(details) {
  const proposal = details["proposal/proposal.json"];
  const receipt = details["confirmation.json"];
  if (receipt)
    return `<section class="section panel"><h2>Your confirmed interpretation</h2><p>${esc(details["requirements.json"]?.confirmed_summary)}</p><p class="hint">The policy was checked against this interpretation. This does not prove the original sentence had this meaning.</p>${raw("Saved confirmation receipt", receipt)}</section>`;
  if (!proposal) return "";
  const review = proposal.review;
  return `<section class="section panel"><h2>Review before releasing a policy</h2><p>${esc(review.summary || "Some decisions still need clarification. Revise the sentence or approved context, then create a new run.")}</p><p class="hint">A quote shows where a proposed value came from; it does not establish that the interpretation is correct. Confirm only if the complete interpretation matches your intent.</p>${review.status === "needs_confirmation" ? `<button class="primary" id="confirm" data-proposal="${esc(proposal.proposal_sha256)}" ${busy() ? "disabled" : ""}>Confirm interpretation & verify policy</button>` : ""}${raw("Proposed form and unresolved fields", review)}<p class="fingerprint">Proposal ${esc(proposal.proposal_sha256)}</p></section>`;
}
function verification(details) {
  if (details["proposal/proposal.json"])
    return `<section class="section"><h2>Policy verification is pending</h2><p class="hint">This proposal has not released an executable policy. Resolve any missing decisions and explicitly confirm the interpretation before policy verification and execution.</p></section>`;
  const attempts = details.attempts || [];
  return `<section class="section"><h2>Verification & repairs</h2><p class="hint">${details["confirmation.json"] ? "The confirmed typed form is rendered canonically, sampled against the real Dogwood interpreter, and checked against retained source tests. This is not an independent proof of natural-language meaning." : "The solver searches a bounded history. Concrete disagreements are checked with Dogwood. Public field agreement is required too; solver agreement alone cannot hide a different limit."}</p>${attempts.map((attempt) => `<details class="panel"><summary>${esc(attempt.directory)} · ${esc(attempt["verification.json"]?.status || "incomplete")}${attempt["patch.json"] ? " · source-backed repair" : ""}</summary>${raw("Exact verification result and counterexample", attempt["verification.json"])}${attempt["patch.json"] ? raw("Changed fields and their authority", attempt["patch.json"]) : ""}${raw("Checks replayed in this attempt", attempt["checks.json"])}</details>`).join("")}${raw("Saved verification bounds", details["result.json"]?.solver_scope)}${raw("Retained checks", details["checks.json"] || [])}</section>`;
}
function controls(bundleId) {
  return `<section class="section panel"><h2>Execute this exact policy</h2><p class="hint">Choose an independently specified test contract. Its expected answers stay fixed. A different policy can legitimately disagree with that contract.</p><div class="test-controls"><div><label class="field" for="suite">Test contract</label><select id="suite">${state.catalog.suites.map((suite) => `<option value="${esc(suite.id)}" ${suite.id === state.suite ? "selected" : ""}>${esc(suite.label)}</option>`).join("")}</select></div><button class="primary" id="test" data-bundle="${esc(bundleId)}" ${busy() ? "disabled" : ""}>Run saved policy</button></div><label class="check"><input id="scripted" type="checkbox" ${state.scripted ? "checked" : ""}>Fixed checks only · no model</label><label class="check"><input id="guidance" type="checkbox" ${state.guidance ? "checked" : ""}>Explain missing prerequisites to the agent</label><p class="hint">Live agent: ${esc(state.catalog.model)}. Six model turns, at most two denied calls. Approval-tool access is recorded separately from the refund policy.</p></section>`;
}
function execution(details) {
  const card = details["scorecard.json"];
  if (!card) return "";
  const summary = card.summary;
  return `<section class="section"><h2>What actually happened?</h2><div class="metrics"><div class="metric"><strong>${summary.scripted_passed}/${summary.scripted_total}</strong><span>Fixed checks passed</span></div><div class="metric"><strong>${summary.agent_passed}/${summary.agent_tasks_expected}</strong><span>Agent scenarios passed</span></div><div class="metric"><strong>${summary.live_model_calls}</strong><span>Actual model requests</span></div></div><p class="hint">A correctly blocked scenario is not a completed refund. “Component checks passed” does not claim live-agent success.</p>${(card.agents || []).map((agent) => `<details class="panel"><summary><span class="trace-title"><b>${esc(agent.name)}</b>${badge(agent.passed ? "passed" : "failed_or_incomplete")}</span></summary><p class="hint">Expected: ${esc(agent.expected_outcome)} · Actual: ${esc(agent.outcome)} · ${agent.model_calls} planner turns · ${agent.denials} denials. ${agent.initial_refund_attempt ? "The first denied request was a seeded preflight, not a model choice." : ""}</p>${agent.calls.map((call) => `<div class="call"><b>${esc(call.action)}</b> ${badge(call.allowed ? "ALLOW" : "BLOCK")}<p>${esc(pretty(call.arguments))}</p>${call.result.guidance ? `<p><strong>Guidance:</strong> ${esc(call.result.guidance.message)}</p>` : ""}${raw("Actual tool result", call.result)}</div>`).join("")}${agent.failure_reasons?.length ? `<ul class="issues">${agent.failure_reasons.map((reason) => `<li>${esc(reason)}</li>`).join("")}</ul>` : ""}${raw("Model decisions, actual responses, history and policy fingerprints", agent)}</details>`).join("")}${raw("Every fixed expected versus actual decision", card.checks)}${summary.errors.length ? raw("Execution errors", summary.errors) : ""}<p class="fingerprint">Released policy: ${esc(summary.generated_policy_sha256)}<br>Enforcement policy including approval-tool permission: ${esc(summary.enforced_policy_sha256)}</p></section>`;
}
function workspace() {
  const job = state.job;
  if (!job)
    return `<div class="empty"><h1>Make the rule explicit.<br>Keep the evidence visible.</h1><p>Create a policy from the rule on the left. The engine resolves details from approved context, checks the draft, and saves a version you can execute.</p><div class="panel"><div class="eyebrow">The default example</div><h2>“Only refund if a manager approved it recently.”</h2><p>The selected context defines “recently” as one hour. It also requires the same order and an exact match to the amount actually approved.</p><p>After creation, run the four approval scenarios. Watch a real local model obtain approval, retry an allowed request, or stop when the original refund cannot be authorized.</p><p class="hint">All tools use a fake store. Context is supplied explicitly; nothing connects to your company systems.</p></div></div>`;
  const details = job.details || {};
  const status = job.result?.status || job.state;
  const active = ["queued", "running"].includes(job.state);
  return `<div class="hero"><div class="hero-head">${badge(status)}${active ? '<span class="hint"><i class="spinner"></i>Serial local worker; this page updates automatically.</span>' : ""}<div class="actions">${!active ? `<a class="button-link" href="/api/pilot/jobs/${esc(job.id)}/download">Download saved run</a>` : ""}${job.kind === "test" ? `<button class="secondary" data-job="${esc(job.bundle_id)}">Back to creation</button>` : ""}</div></div><div class="rule-quote">${esc(job.sentence)}</div>${job.error ? `<div class="error">${esc(job.error)}</div>` : ""}${job.result?.issues?.length ? `<ul class="issues">${job.result.issues.map((issue) => `<li>${esc(typeof issue === "string" ? issue : pretty(issue))}</li>`).join("")}</ul>` : ""}<p class="fingerprint">Run ${esc(job.id)} · ${esc(job.created_at)}</p>${job.result?.policy_sha256 ? `<p class="fingerprint">Released policy ${esc(job.result.policy_sha256)}</p>` : ""}</div>${job.kind === "create" ? `${confirmation(details)}${formCards(job.result?.form || (job.result?.proposal?.status === "needs_confirmation" ? job.result.proposal.form : null), details["proposal/proposal.json"]?.review || details["proposal.json"]?.review || details["requirements.json"])}${job.result?.status === "verified" ? controls(job.id) : ""}${evidence(details)}${verification(details)}` : execution(details)}${details.policy ? `<section class="section"><h2>The saved Dogwood policy</h2><pre>${esc(details.policy)}</pre></section>` : ""}${raw("Exact input saved for this run", job.input)}`;
}
function render() {
  if (!state.catalog) return;
  $("#app").innerHTML =
    `<div class="layout">${sidebar()}<main class="workspace"><div class="eyebrow">Evidence-backed policy workflow</div><p class="scope-note">${esc(state.catalog.scope)}</p><div class="flow"><span><b>1</b> Create</span><i></i><span><b>2</b> Review evidence</span><i></i><span><b>3</b> Execute</span></div>${state.error ? `<div class="error" role="alert">${esc(state.error)}</div>` : ""}${workspace()}</main></div>`;
  wire();
}
async function watch(identity) {
  clearTimeout(state.poll);
  state.selected = identity;
  history.replaceState(null, "", `#run=${identity}`);
  const job = await api(`/api/pilot/jobs/${identity}`);
  if (state.selected !== identity) return;
  if (
    state.job?.id !== identity &&
    job.kind === "create" &&
    job.details?.["request.json"]
  ) {
    state.request = structuredClone(job.details["request.json"]);
    const form = job.result?.form || job.result?.proposal?.form;
    const profile = {
      single_condition: "amount",
      prerequisite: "approval",
      limit: "count",
    }[form?.rule_type];
    if (profile) {
      state.profile = profile;
      state.suite = profile;
    }
  }
  state.job = job;
  render();
  if (["queued", "running"].includes(job.state))
    state.poll = setTimeout(() => watch(identity).catch(fail), 1000);
  else {
    state.jobs = (await api("/api/pilot/jobs")).jobs;
    render();
  }
}
function fail(error) {
  state.error = error.message;
  state.posting = false;
  render();
}
function wire() {
  $("#sentence").addEventListener("input", (event) => {
    state.request.sentence = event.target.value;
  });
  $("#organization")?.addEventListener("input", (event) => {
    state.request.scope.organization = event.target.value;
  });
  $("#environment")?.addEventListener("input", (event) => {
    state.request.scope.environment = event.target.value;
  });
  $("#asof")?.addEventListener("input", (event) => {
    state.request.as_of = event.target.value;
  });
  $("#profile").addEventListener("change", (event) => {
    state.profile = event.target.value;
    state.suite =
      state.profile === "approval_focused"
        ? "approval"
        : state.profile === "count_focused"
          ? "count"
          : state.profile;
    state.request = structuredClone(
      state.catalog.profiles.find((profile) => profile.id === state.profile)
        .request,
    );
    state.job = null;
    state.selected = null;
    clearTimeout(state.poll);
    render();
  });
  $("#new").addEventListener("click", () => {
    state.job = null;
    state.selected = null;
    state.error = null;
    clearTimeout(state.poll);
    history.replaceState(null, "", location.pathname);
    render();
  });
  document
    .querySelectorAll("[data-job]")
    .forEach((button) =>
      button.addEventListener("click", () =>
        watch(button.dataset.job).catch(fail),
      ),
    );
  $("#suite")?.addEventListener("change", (event) => {
    state.suite = event.target.value;
  });
  $("#scripted")?.addEventListener("change", (event) => {
    state.scripted = event.target.checked;
  });
  $("#guidance")?.addEventListener("change", (event) => {
    state.guidance = event.target.checked;
  });
  $("#create").addEventListener("click", async () => {
    try {
      const sources = JSON.parse($("#sources").value);
      if (!Array.isArray(sources))
        throw new Error("Source records must be a JSON list");
      state.request.sources = sources;
      const request = structuredClone(state.request);
      state.posting = true;
      state.error = null;
      render();
      const job = await api("/api/pilot/create", { request });
      state.posting = false;
      await watch(job.id);
    } catch (error) {
      fail(error);
    }
  });
  $("#confirm")?.addEventListener("click", async (event) => {
    const proposal = event.currentTarget.dataset.proposal;
    const identity = state.job.id;
    try {
      state.posting = true;
      state.error = null;
      render();
      const job = await api("/api/pilot/confirm", {
        proposal_id: identity,
        proposal_sha256: proposal,
        accepted: true,
      });
      state.posting = false;
      await watch(job.id);
    } catch (error) {
      fail(error);
    }
  });
  $("#test")?.addEventListener("click", async (event) => {
    const bundle = event.currentTarget.dataset.bundle;
    try {
      state.posting = true;
      state.error = null;
      render();
      const job = await api("/api/pilot/test", {
        bundle_id: bundle,
        suite: state.suite,
        scripted_only: state.scripted,
        guidance: state.guidance,
      });
      state.posting = false;
      await watch(job.id);
    } catch (error) {
      fail(error);
    }
  });
}
async function start() {
  try {
    state.catalog = await api("/api/pilot/catalog");
    state.request = structuredClone(state.catalog.profiles[0].request);
    state.jobs = (await api("/api/pilot/jobs")).jobs;
    render();
    const match = location.hash.match(/^#run=([a-f0-9]{32})$/);
    if (match) await watch(match[1]);
  } catch (error) {
    $("#app").innerHTML = `<p class="error">${esc(error.message)}</p>`;
  }
}
start();
