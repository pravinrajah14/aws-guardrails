"""Scoped evidence selection. Relevance never creates authority."""
import copy
import hashlib
import json
from collections import defaultdict
from datetime import datetime, timezone


DEFAULT_SCOPE = {'organization': 'demo-store', 'environment': 'production'}
KINDS = {'convention', 'requirement', 'example'}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def scope_for(scope=None):
    result = dict(DEFAULT_SCOPE if scope is None else scope)
    if set(result) != {'organization', 'environment'}:
        raise ValueError('Scope requires exactly organization and environment')
    if any(not isinstance(v, str) or not v.strip() or len(v) > 100 for v in result.values()):
        raise ValueError('Scope values must be nonempty strings up to 100 characters')
    return result


def instant(value):
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def select(records, scope, schema_version, now=None):
    scope = scope_for(scope)
    now = now or datetime.now(timezone.utc)
    eligible, excluded = [], []
    for original in records:
        record = copy.deepcopy(original)
        reasons = []
        if any(record.get(k) != v for k, v in scope.items()):
            reasons.append('outside_scope')
        if record.get('review_status') != 'approved':
            reasons.append('not_approved')
        if record.get('kind') not in KINDS:
            reasons.append('unknown_record_kind')
        if record.get('schema_version') != schema_version:
            reasons.append('incompatible_schema')
        if not all(isinstance(record.get(k), str) and record[k].strip()
                   for k in ('id', 'source_id', 'version', 'approved_by')):
            reasons.append('missing_provenance')
        if not isinstance(record.get('values'), dict) or not isinstance(record.get('applies_to'), dict):
            reasons.append('invalid_record')
        try:
            if not record.get('effective_from') or instant(record['effective_from']) > now:
                reasons.append('not_yet_effective')
            if record.get('effective_until') and instant(record['effective_until']) <= now:
                reasons.append('expired')
        except (ValueError, TypeError, AttributeError):
            reasons.append('invalid_effective_date')
        if reasons:
            excluded.append({'id': record.get('id', '(missing)'), 'source_id': record.get('source_id'),
                             'reasons': reasons, 'title': record.get('title', '')})
        else:
            eligible.append(record)

    groups = defaultdict(list)
    for record in eligible:
        groups[(record['source_id'], record['version'])].append(record)
    unique = []
    for group in groups.values():
        contents = {digest({k: v for k, v in r.items() if k not in ('id', 'title')}) for r in group}
        if len(contents) > 1:
            excluded.extend({'id': r['id'], 'source_id': r['source_id'],
                             'reasons': ['inconsistent_source_version'], 'title': r.get('title', '')} for r in group)
            continue
        group.sort(key=lambda r: r['id'])
        unique.append(group[0])
        excluded.extend({'id': r['id'], 'source_id': r['source_id'],
                         'reasons': ['duplicate_source_version'], 'title': r.get('title', '')} for r in group[1:])

    superseded = {old for r in unique for old in r.get('supersedes', [])
                  for candidate in unique if candidate['id'] == old and candidate['kind'] == r['kind']
                  and candidate['applies_to'] == r['applies_to'] and candidate.get('cues', {}) == r.get('cues', {})
                  and set(candidate['values']) <= set(r['values'])}
    active = []
    for record in unique:
        if record['id'] in superseded:
            excluded.append({'id': record['id'], 'source_id': record['source_id'],
                             'reasons': ['superseded'], 'title': record.get('title', '')})
        else:
            active.append(record)
    return {'scope': scope, 'schema_version': schema_version,
            'eligible': sorted(active, key=lambda r: r['id']),
            'excluded': sorted(excluded, key=lambda r: (r['id'], canonical(r['reasons'])))}


def matches(record, form, decision, cue=None):
    if decision not in record.get('values', {}):
        return False
    applicable = record['applies_to']
    if any(form.get(key) != value for key, value in applicable.items()):
        return False
    required_cue = record.get('cues', {}).get(decision)
    return required_cue is None or required_cue == cue


def decision(selection, form, key, cue=None):
    records = [r for r in selection['eligible'] if matches(r, form, key, cue)]
    superseded = {old for record in records for old in record.get('supersedes', [])
                  for candidate in records if candidate['id'] == old and candidate['kind'] == record['kind']}
    records = [record for record in records if record['id'] not in superseded]
    authoritative = [r for r in records if r['kind'] == 'requirement']
    determining = authoritative or [r for r in records if r['kind'] == 'convention']
    support = defaultdict(float)
    contributions = []
    for record in records:
        weight = 1.0 + .25 * len(record['applies_to'])
        if record.get('cues', {}).get(key):
            weight += .5
        value = record['values'][key]
        contributions.append({'id': record['id'], 'source_id': record['source_id'], 'version': record['version'],
                              'kind': record['kind'], 'label': record.get('title', record['id']),
                              'value': value, 'weight': weight, 'can_settle': record in determining,
                              'features': {'scope_match': True, 'approved': True,
                                           'matched_fields': sorted(record['applies_to']),
                                           'cue_match': bool(record.get('cues', {}).get(key))}})
        if record in determining:
            support[canonical(value)] += weight
    values = sorted(support)
    mass = sum(support.values())
    post = [{'value': json.loads(v), 'p': support[v] / mass} for v in values] if mass else []
    settled = len(values) == 1
    return {'settled': settled, 'value': json.loads(values[0]) if settled else None,
            'source': 'requirement' if authoritative else 'approved_convention',
            'conflict': len(values) > 1, 'mass': mass, 'p_top': max(support.values()) / mass if mass else 0,
            'need': 1.0, 'effective_n': len(determining), 'posterior': post, 'evidence': contributions,
            'excluded': selection['excluded'], 'score_kind': 'relative evidence support; not a probability'}


def requirement_conflicts(selection, form):
    conflicts = []
    for record in selection['eligible']:
        if record['kind'] != 'requirement':
            continue
        for key, expected in record['values'].items():
            if matches(record, form, key) and (key not in form or form[key] != expected):
                conflicts.append({'decision': key, 'source_id': record['source_id'],
                                  'expected': expected, 'actual': form.get(key), 'record_id': record['id'],
                                  'reason': 'unrepresented_requirement' if key not in form else 'conflicting_value'})
    return conflicts
