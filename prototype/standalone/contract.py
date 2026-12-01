"""Conservative boundaries for the supported prototype; not a complete NL verifier."""
import math
import re


def score_decision(post, stricter, rho, rho_perm, mass, min_mass):
    if not 0.5 < rho <= rho_perm < 1:
        raise ValueError('Thresholds must satisfy 0.5 < rho <= rho_perm < 1')
    if not post or any(not math.isfinite(p) or p < 0 for p in post.values()):
        raise ValueError('Evidence scores must be finite and nonnegative')
    if abs(sum(post.values()) - 1) > 1e-8:
        raise ValueError('Evidence scores must sum to one')
    top = max(post, key=post.get)
    rival = any(v != top and p >= 0.1 and stricter(v, top) for v, p in post.items())
    need = rho_perm if rival else rho
    return dict(top=top, settled=mass > 0 and mass >= min_mass and post[top] >= need,
                p_top=post[top], need=need, stricter_rival=rival)


def input_issues(sentence, facts, form, schema):
    issues = []
    references = facts.get('context_references', [])
    if len(references) > 1 or references and ('money' in facts or 'count' in facts):
        issues.append('Multiple explicit or referenced thresholds need a richer condition template.')
    if references and re.search(r'\b(?:not\s+(?:over|under|above|below|exceeding|exceeds|at least|at most|greater|less|more|fewer|exactly|equal)|no\s+(?:fewer|less)|different from|unequal to|other than)\b', sentence, re.I):
        issues.append('Negated comparisons against referenced thresholds require review.')
    if references and form.get('rule_type') not in ('single_condition', 'limit'):
        issues.append('Referenced applicability thresholds in this rule family require review.')
    if references and form.get('rule_type') == 'limit' and re.search(r"\b(?:do not|don't|never|no)\s+limit\b", sentence, re.I):
        issues.append('Removing a referenced count limit requires review.')
    if form.get('rule_type') == 'limit':
        if form.get('per') not in (None, 'agent', 'customer') or form.get('count_what') not in (None, 'attempts', 'completed'):
            issues.append('The count population and event kind must be supported explicitly.')
        if form.get('per') == 'customer' and 'customer' not in schema['tools'].get(form.get('action'), {}).get('input', {}):
            issues.append('A per-customer limit requires a customer field on the controlled tool.')
    if re.search(r'\$[\d,]+\.\d+', sentence):
        issues.append('Currency fractions need an explicit unit mapping; this prototype supports whole currency units only.')
    if len(re.findall(r'\$[\d,]+(?:\.\d+)?', sentence)) > 1:
        issues.append('Multiple monetary thresholds need a richer condition template.')
    if 'money' in facts and 'env' in facts:
        issues.append('This rule combines an amount and environment condition; the current template supports one condition.')
    if re.search(r'\b(unless|except|either|or else)\b', sentence, re.I):
        issues.append('Exceptions and alternative branches require review before drafting.')
    if re.search(r'\b(calendar|business|working)\s+(day|hour)|\bmidnight\b', sentence, re.I):
        issues.append('Calendar boundaries require a timezone and calendar-aware template.')
    tool = schema['tools'].get(form.get('action'), {})
    if 'money' in facts and not any(t == 'Long' for t in tool.get('input', {}).values()):
        issues.append('The selected tool has no numeric input for the stated amount.')
    ev = schema['tools'].get(form.get('evidence_action') or form.get('trigger_action'), {})
    if 'role' in facts and not any('role' in f for f in ev.get('output', {})):
        issues.append('The selected evidence tool cannot represent the stated approver role.')
    if 'percent' in facts and not any(t == 'Long' for t in ev.get('output', {}).values()):
        issues.append('The selected evidence tool cannot represent the stated percentage.')
    if form.get('evidence_outcome') == 'attempt' and (form.get('evidence_role') or form.get('evidence_min')):
        issues.append('An approval request alone cannot establish a response role or result condition.')
    if 'same_item' in facts and ev:
        wanted = set(facts['same_item']['value']) - {'ALL_SHARED'}
        shared = set(tool.get('input', {})) & set(ev.get('input', {}))
        if not wanted <= shared:
            issues.append('Some stated matching fields do not exist on both tools.')
    return issues
