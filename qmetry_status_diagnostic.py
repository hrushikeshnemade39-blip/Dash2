"""Inspect QMetry cycle response *shapes* without printing data or credentials.

Run from the dashboard directory: python qmetry_status_diagnostic.py
The script uses the documented read-only QMetry Server/DC 4.14 cycle search.
It reads at most 3 pages of 50 cycles and never retrieves test executions.
"""
from __future__ import annotations

from collections import Counter

from jira_client import request_json
from qmetry_v414_client import QMetryServer414, _CYCLE_FIELDS

PAGE_SIZE = 50
MAX_PAGES = 3


def field_shape(record, key):
    """Return a fixed, non-sensitive category; never include source values."""
    if key not in record:
        return 'missing'
    value = record[key]
    if value is None:
        return 'null'
    if isinstance(value, dict):
        if 'name' not in value:
            return 'object_without_name'
        name = value['name']
        if isinstance(name, str) and name.strip():
            return 'object_with_nonempty_string_name'
        if name is None:
            return 'object_with_null_name'
        return 'object_with_invalid_name'
    if isinstance(value, str):
        return 'nonempty_string' if value.strip() else 'empty_string'
    if isinstance(value, list):
        return 'array'
    if isinstance(value, bool):
        return 'boolean'
    if isinstance(value, (int, float)):
        return 'number'
    return 'other'


def _names(value):
    if value is None:
        return set(), True
    if not isinstance(value, list):
        return set(), False
    found = set()
    for item in value:
        name = item.get('name') if isinstance(item, dict) else item
        if not isinstance(name, str):
            return set(), False
        found.add(name.strip().casefold())
    return found, True


def track_scope(record, track_config):
    """Classify matching without printing names or values."""
    if 'labels' not in record or 'components' not in record:
        return 'unknown'
    labels, labels_valid = _names(record['labels'])
    components, components_valid = _names(record['components'])
    if not labels_valid or not components_valid:
        return 'unknown'
    for rules in track_config.values():
        if not isinstance(rules, dict):
            return 'unknown'
        for key, actual in (('labels', labels), ('components', components)):
            values = rules.get(key, [])
            if not isinstance(values, (list, tuple)):
                return 'unknown'
            if any(isinstance(item, str) and item.strip().casefold() in actual
                   for item in values if item):
                return 'matched'
    return 'other'


def summarize(records, track_config):
    counts = Counter()
    for record in records:
        if not isinstance(record, dict):
            counts['invalid_record'] += 1
            continue
        scope = track_scope(record, track_config)
        counts['scope_' + scope] += 1
        counts['status_' + scope + '_' + field_shape(record, 'status')] += 1
        for field in ('key', 'projectId', 'status', 'labels', 'components', 'isAutomated', 'testcaseCount'):
            if field not in record:
                counts['missing_' + field] += 1
    return counts


def collect(client):
    """Read at most three pages; validate paging without displaying content."""
    records, offset, expected_total = [], 0, None
    for _ in range(MAX_PAGES):
        data = request_json(
            client.session,
            'POST',
            client.base_url + '/testcycles/search',
            timeout=client.settings.get('timeout', 30),
            verify=client.settings.get('verify', True),
            params={'startAt': offset, 'maxResults': PAGE_SIZE, 'fields': _CYCLE_FIELDS},
            json={'filter': {'projectId': client.project_id}},
        )
        if not isinstance(data, dict) or not isinstance(data.get('data'), list):
            raise ValueError('invalid page')
        start, total, page = data.get('startAt'), data.get('total'), data['data']
        if (isinstance(start, bool) or not isinstance(start, int) or start != offset
                or isinstance(total, bool) or not isinstance(total, int) or total < 0
                or expected_total is not None and expected_total != total
                or len(page) > PAGE_SIZE or offset + len(page) > total
                or not page and offset < total):
            raise ValueError('inconsistent page')
        expected_total = total
        records.extend(page)
        offset += len(page)
        if offset >= total:
            break
    return records, expected_total is not None and offset < expected_total


def main():
    try:
        import config
        client = QMetryServer414(
            config.QMETRY_SETTINGS, config.QMETRY_PROJECT_ID,
            config.TRACK_CONFIG, config.IN_PROGRESS_STATUSES,
        )
        records, has_more = collect(client)
        counts = summarize(records, config.TRACK_CONFIG)
    except Exception:
        # Never print exception details: libraries, gateways or custom configs
        # could include headers, URLs, request bodies or credentials in them.
        print('Diagnostic could not complete. Check local configuration and access; no raw error details were printed.')
        return 1
    print('QMetry status-shape diagnostic (no source values or credentials)')
    print('Sampled cycles:', len(records))
    print('Additional cycles beyond sample:', 'yes' if has_more else 'no')
    print('Track matches:', counts['scope_matched'])
    print('Other cycles:', counts['scope_other'])
    print('Track match unknown due to field shape:', counts['scope_unknown'])
    print('Invalid non-object records:', counts['invalid_record'])
    print('Status shapes by scope:')
    for key in sorted(key for key in counts if key.startswith('status_')):
        print(' ', key, '=', counts[key])
    print('Requested fields missing from sampled cycles:')
    missing = [key for key in sorted(counts) if key.startswith('missing_')]
    if not missing:
        print('  none')
    for key in missing:
        print(' ', key, '=', counts[key])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
