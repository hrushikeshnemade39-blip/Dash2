"""Classify cycles and reduce execution attempts to current planned instances.

The adapter supplies one row per planned instance, including a Not Executed row
when there are no attempts. Multiple attempts share (cycle_key, instance_id).
Instances must be stable identifiers supplied by QMetry, not test-case keys
unless the installation guarantees a case occurs only once in a cycle.
"""
from __future__ import annotations

import re
from collections import Counter
import pandas as pd

CYCLE_COLUMNS = ['key', 'summary', 'labels', 'components', 'status', 'updated', 'created', 'track', 'execution_type', 'firmware', 'release']
ATTEMPT_COLUMNS = ['cycle_key', 'case_key', 'instance_id', 'attempt_id', 'status', 'executed_at', 'is_current', 'case_labels', 'case_workflow_status', 'case_summary', 'case_components', 'case_updated']
CURRENT_COLUMNS = ATTEMPT_COLUMNS + ['track', 'execution_type', 'firmware', 'release']
# These are current QMetry results which the reporting policy excludes from
# planned and execution metrics. Keep their identity in audit rows.
EXCLUDED_STATUSES = frozenset({'Not Applicable', 'Deferred'})
DEFAULT_STATUS_ALIASES = {
    'passed': 'Passed', 'pass': 'Passed',
    'failed': 'Failed', 'fail': 'Failed',
    'blocked': 'Blocked', 'block': 'Blocked',
    'work in progress': 'Work in Progress', 'in progress': 'Work in Progress', 'wip': 'Work in Progress',
    'not executed': 'Not Executed', 'not run': 'Not Executed', 'unexecuted': 'Not Executed',
    'not started': 'Not Executed', 'to do': 'Not Executed',
    'not applicable': 'Not Applicable', 'deferred': 'Deferred',
}

class DataValidationError(ValueError):
    """The data cannot be safely interpreted as current execution progress."""

def filter_in_progress_cycles(cycles, statuses):
    """Return only cycles in configured workflow statuses; reject missing statuses."""
    accepted = {str(status).strip().casefold() for status in (statuses or [])
                if status is not None and str(status).strip()}
    if not accepted:
        raise DataValidationError('IN_PROGRESS_STATUSES must contain at least one status.')
    if any(not str(cycle.get('status') or '').strip() for cycle in cycles):
        raise DataValidationError('A discovered cycle has no status; configure the cycle status mapping before filtering in-progress runs.')
    return [cycle for cycle in cycles if str(cycle['status']).strip().casefold() in accepted]

def _text(value):
    return '' if value is None or (isinstance(value, float) and pd.isna(value)) else str(value).strip()

def _list(value):
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return []
    if isinstance(value, (list, tuple, set)):
        return [_text(v.get('name', '') if isinstance(v, dict) else v) for v in value if _text(v.get('name', '') if isinstance(v, dict) else v)]
    return [_text(value)] if _text(value) else []

def _extract(text, pattern):
    if not pattern:
        return ''
    match = re.search(pattern, text, flags=re.IGNORECASE)
    if not match:
        return ''
    return _text(match.group(1) if match.lastindex else match.group(0))

def _matches(value, candidates):
    values = {x.casefold() for x in value}
    return bool(values.intersection(_text(x).casefold() for x in candidates if _text(x)))

def _case_labels(value):
    """Represent known case labels immutably; preserve unknown as None."""
    if value is None:
        return None
    if not isinstance(value, (list, tuple)):
        return None
    if any(not isinstance(label, str) or not label.strip() for label in value):
        return None
    return tuple(sorted({label.strip() for label in value}, key=str.casefold))

def case_label_options(current):
    """List available case-label names; unavailable metadata is not guessed."""
    if current is None or current.empty or 'case_labels' not in current.columns:
        return []
    result = {}
    for labels in current['case_labels']:
        if not isinstance(labels, (list, tuple)):
            continue
        for label in labels:
            if isinstance(label, str) and label.strip():
                result.setdefault(label.strip().casefold(), label.strip())
    return sorted(result.values(), key=str.casefold)

def filter_by_case_labels(current, labels):
    """Match any selected label. Refuse to exclude rows with unknown labels."""
    if not labels:
        return current.copy()
    selected = {_text(label).casefold() for label in labels if _text(label)}
    if not selected:
        return current.copy()
    if current.empty:
        return current.copy()
    if 'case_labels' not in current.columns:
        raise DataValidationError('Test-case labels are unavailable for this snapshot; cannot safely filter counts.')
    if any(_case_labels(value) is None for value in current['case_labels']):
        raise DataValidationError('Some test-case labels are unavailable for the selected cycles; cannot safely filter counts.')
    return current[current['case_labels'].map(lambda values: any(value.casefold() in selected for value in values))].copy()

def _classify(cycle, config, execution_type_source='keywords_first'):
    """Return (track, kind, exclusion reason, nonfatal notice).

    Configured naming rules can take precedence over QMetry's cycle type;
    ambiguous naming matches cannot be guessed under that policy.
    """
    matched = []
    for track, rules in config.items():
        if _matches(cycle['labels'], rules.get('labels', [])) or _matches(cycle['components'], rules.get('components', [])):
            matched.append(track)
    if len(matched) != 1:
        return None, None, 'unmatched' if not matched else 'matched multiple tracks', ''
    track = matched[0]
    rules = config[track]
    # Component names define the track scope; a shared component may mention
    # automation even when the individual run is manual (or vice versa).
    # Use the run's name and labels for the agreed execution-type override.
    searchable = [cycle['summary'].casefold()] + [x.casefold() for x in cycle['labels']]
    manual = any(_text(k).casefold() in text for text in searchable for k in rules.get('manual_keywords', []) if _text(k))
    automation = any(_text(k).casefold() in text for text in searchable for k in rules.get('automation_keywords', []) if _text(k))
    if execution_type_source == 'keywords_first' and manual and automation:
        return track, None, 'has ambiguous manual and automation naming rules', ''
    keyword_type = ('Manual' if manual else 'Automation') if manual != automation else None
    raw_type = cycle.get('execution_type')
    if raw_type is not None and _text(raw_type):
        if not isinstance(raw_type, str):
            return track, None, 'has invalid structured execution type; expected Manual or Automated', ''
        kind = {'manual': 'Manual', 'automated': 'Automation', 'automation': 'Automation'}.get(raw_type.strip().casefold())
        if not kind:
            return track, None, 'has unrecognized structured execution type; expected Manual or Automated', ''
        if execution_type_source == 'keywords_first' and keyword_type:
            return track, keyword_type, '', ''
        notice = ''
        if keyword_type and kind != keyword_type:
            notice = 'structured execution type conflicts with naming rules; using the structured type.'
        return track, kind, '', notice
    if manual == automation:
        return track, None, 'has ambiguous or missing execution type', ''
    return track, 'Manual' if manual else 'Automation', '', ''

def normalize_status(status, aliases=None):
    mapping = dict(DEFAULT_STATUS_ALIASES)
    if aliases:
        for key, value in aliases.items():
            if value not in {'Passed', 'Failed', 'Blocked', 'Work in Progress', 'Not Executed', *EXCLUDED_STATUSES}:
                raise DataValidationError(f'Invalid canonical status for {key!r}: {value!r}')
            mapping[_text(key).casefold()] = value
    # These explicit reporting rules override older config aliases, including
    # an existing mapping to Not Executed. The original result stays visible.
    mapping.update({'not applicable': 'Not Applicable', 'deferred': 'Deferred'})
    canonical = mapping.get(_text(status).casefold())
    if not canonical:
        raise DataValidationError(f'Unknown or missing execution status {status!r}; configure a status alias before reporting.')
    return canonical


def reportable_assignments(current):
    """Exclude the agreed current statuses only after attempt reduction.

    This preserves all current rows for audit. Earlier excluded attempts do
    not exclude an assignment whose latest result is a reportable status.
    """
    if current is None:
        return current
    if current.empty:
        return current.copy()
    return current.loc[~current['status'].isin(EXCLUDED_STATUSES)].copy()

def prepare_data(cycles, executions, track_config, *, firmware_pattern='', release_pattern='', status_aliases=None, execution_type_source='keywords_first'):
    """Return (classified cycles, raw attempts, current instances, warnings).

    Warn and exclude cycles with ambiguous track/type. Refuse incomplete or
    chronologically ambiguous instance data rather than guessing current status.
    """
    if execution_type_source not in ('keywords_first', 'qmetry_first'):
        raise DataValidationError("execution_type_source must be 'keywords_first' or 'qmetry_first'.")
    cycle_rows, warnings = [], []
    seen = set()
    for record in cycles:
        cycle = dict(record)
        key = _text(cycle.get('key'))
        if not key or key in seen:
            raise DataValidationError(f'Missing or duplicate cycle key: {key!r}')
        seen.add(key)
        cycle['key'] = key
        cycle['summary'] = _text(cycle.get('summary'))
        cycle['labels'] = _list(cycle.get('labels'))
        cycle['components'] = _list(cycle.get('components'))
        track, kind, reason, notice = _classify(cycle, track_config, execution_type_source)
        if reason:
            warnings.append(f'{key}: {reason}; excluded from metrics.')
            continue
        if notice:
            warnings.append(f'{key}: {notice}')
        cycle['track'], cycle['execution_type'] = track, kind
        cycle['firmware'] = _text(cycle.get('firmware')) or _extract(cycle['summary'], firmware_pattern)
        cycle['release'] = _text(cycle.get('release')) or _extract(cycle['summary'], release_pattern)
        cycle_rows.append(cycle)
    cycle_df = pd.DataFrame(cycle_rows).reindex(columns=CYCLE_COLUMNS)
    lookup = {r['key']: r for r in cycle_rows}
    attempt_rows = []
    for item in executions:
        r = dict(item)
        cycle_key = _text(r.get('cycle_key'))
        if cycle_key not in seen:
            raise DataValidationError(f'Execution references unknown cycle {cycle_key!r}.')
        if cycle_key not in lookup:
            continue
        instance = _text(r.get('instance_id'))
        if not instance:
            raise DataValidationError(f'{cycle_key}: missing planned instance identifier.')
        r['cycle_key'], r['instance_id'] = cycle_key, instance
        r['case_key'] = _text(r.get('case_key'))
        r['attempt_id'] = _text(r.get('attempt_id'))
        r['status'] = normalize_status(r.get('status'), status_aliases)
        r['executed_at'] = _text(r.get('executed_at'))
        r['case_labels'] = _case_labels(r.get('case_labels'))
        r['case_components'] = _case_labels(r.get('case_components'))
        # These are case metadata, distinct from the execution result. A
        # missing status remains unknown and must not imply not automated.
        for name in ('case_workflow_status', 'case_summary', 'case_updated'):
            value = r.get(name)
            r[name] = value.strip() if isinstance(value, str) and value.strip() else None
        if r['case_updated'] is not None and pd.isna(pd.to_datetime(r['case_updated'], errors='coerce', utc=True)):
            r['case_updated'] = None
        marker = r.get('is_current')
        if marker is not None and not isinstance(marker, bool):
            raise DataValidationError(f'{cycle_key}/{instance}: is_current must be true or false when supplied.')
        r['is_current'] = marker
        if r['executed_at'] and pd.isna(pd.to_datetime(r['executed_at'], errors='coerce', utc=True)):
            raise DataValidationError(f'{cycle_key}/{instance}: invalid execution timestamp {r["executed_at"]!r}.')
        attempt_rows.append(r)
    attempts = pd.DataFrame(attempt_rows).reindex(columns=ATTEMPT_COLUMNS)
    current_rows = []
    if not attempts.empty:
        # Preserve all source rows for audit; deduplicate exact repeats for reduction.
        # Metadata is not attempt identity. Compare it separately so an API
        # duplicate with conflicting case status cannot be silently guessed.
        metadata_fields = ('case_labels', 'case_workflow_status', 'case_summary', 'case_components', 'case_updated')
        dedup = attempts.drop_duplicates(subset=[c for c in ATTEMPT_COLUMNS if c not in metadata_fields])
        list_groups = {name: attempts.groupby(['cycle_key', 'instance_id'], sort=False, dropna=False)[name].agg(list).to_dict()
                       for name in ('case_labels', 'case_components')}
        metadata_groups = {name: attempts.groupby(['cycle_key', 'instance_id'], sort=False, dropna=False)[name].agg(list).to_dict()
                           for name in ('case_workflow_status', 'case_summary', 'case_updated')}
        for (cycle_key, instance), group in dedup.groupby(['cycle_key', 'instance_id'], sort=False, dropna=False):
            normalized_lists = {}
            for name in ('case_labels', 'case_components'):
                values = list_groups[name][(cycle_key, instance)]
                known = [value for value in values if value is not None]
                canonical = {tuple(sorted({x.casefold() for x in value})) for value in known}
                consistent = len(canonical) <= 1
                if not consistent:
                    if name == 'case_labels':
                        warnings.append(f'{cycle_key}/{instance}: conflicting test-case labels; label filtering is unavailable for this assignment.')
                    else:
                        warnings.append(f'{cycle_key}/{instance}: conflicting case_components; the field is unavailable for this assignment.')
                normalized_lists[name] = known[0] if consistent and len(known) == len(values) else None
            case_keys = set(group['case_key']) - {''}
            if len(case_keys) > 1:
                raise DataValidationError(f'{cycle_key}/{instance}: conflicting test cases for one planned instance.')
            identified = group[group['attempt_id'] != '']
            if identified['attempt_id'].duplicated().any():
                raise DataValidationError(f'{cycle_key}/{instance}: conflicting rows for the same attempt ID.')
            markers = group['is_current']
            if markers.notna().any():
                if markers.isna().any():
                    raise DataValidationError(f'{cycle_key}/{instance}: current-result markers are missing from some attempts.')
                current = group.loc[markers.eq(True)]
                if len(current) != 1:
                    raise DataValidationError(f'{cycle_key}/{instance}: expected exactly one current-result marker.')
                row = current.iloc[0].to_dict()
            elif len(group) > 1:
                dates = pd.to_datetime(group['executed_at'].replace('', None), errors='coerce', utc=True)
                if dates.isna().any():
                    raise DataValidationError(f'{cycle_key}/{instance}: multiple attempts require execution timestamps.')
                latest = group.loc[dates == dates.max()]
                if len(latest) > 1 and latest['status'].nunique() > 1:
                    raise DataValidationError(f'{cycle_key}/{instance}: latest attempts have conflicting statuses at the same timestamp.')
                row = latest.iloc[-1].to_dict()
            else:
                row = group.iloc[0].to_dict()
            row.update(normalized_lists)
            for name in ('case_workflow_status', 'case_summary', 'case_updated'):
                values = metadata_groups[name][(cycle_key, instance)]
                present = [value for value in values if isinstance(value, str) and value.strip()]
                unique = {value.casefold() for value in present}
                row[name] = present[0] if len(present) == len(values) and len(unique) == 1 else None
                if len(unique) > 1:
                    warnings.append(f'{cycle_key}/{instance}: conflicting {name}; the field is unavailable for this assignment.')
            for name in ('track', 'execution_type', 'firmware', 'release'):
                row[name] = lookup[cycle_key][name]
            current_rows.append(row)
    current = pd.DataFrame(current_rows).reindex(columns=CURRENT_COLUMNS)
    return cycle_df, attempts, current, warnings
