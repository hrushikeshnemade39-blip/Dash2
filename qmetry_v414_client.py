"""Read-only adapter for QMetry for Jira Server/DC Open API 4.14.

Operations, request and field schemas come from the vendor's QTM4J Server 4.14.0
and 4.14.4 OpenAPI specifications. The linked test-case response identifies the
current execution; the separate executions endpoint is used for history.
"""
from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote
import pandas as pd
from jira_client import APIError, make_session, request_json
from qmetry_client import QMetryAdapter

_BASE = '/rest/qtm4j/qapi/latest'
_CYCLE_FIELDS = 'key,summary,projectId,isAutomated,status,labels,components,created,updated,testcaseCount'
_CASE_FIELDS = 'id,key,projectId,versionNo,testCycleTestCaseMapId,testCaseExecutionId,executionResult,labels,status,summary,components,updated'


class CycleStatusUnavailable(APIError):
    """The requested run was identified, but its status was unavailable."""


class DiscoveredCycles(list):
    """List of eligible cycles plus explicitly skipped unknown-status runs.

    Behaves like the original list so existing callers remain compatible. The
    metadata travels with cached copies of the discovery result.
    """
    def __init__(self, cycles=(), skipped=()):
        super().__init__(cycles)
        self.skipped = list(skipped)


def _safe_cycle_key(value):
    """Do not echo arbitrary server-provided strings in diagnostics."""
    return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,50}-TR-[0-9]{1,18}', value) else 'selected test run'


def _phase_error(phase, exc):
    """Add a fixed operation label without disclosing URLs, records or secrets.

    request_json is the shared HTTP boundary. Preserve an HTTP status number or
    one of its explicitly safe static failure categories, never its raw error.
    """
    message = str(exc)
    match = re.search(r'\bHTTP\s+([1-5]\d{2})\b', message, re.IGNORECASE)
    if match:
        code = match.group(1)
        reason = f'HTTP {code}' + (' (rate limit)' if code == '429' else '') + '.'
    else:
        safe_prefixes = (
            ('Server retry limit reached', 'Server retry limit reached; no HTTP status was available.'),
            ('TLS connection failed', 'TLS certificate validation failed.'),
            ('Proxy connection failed', 'Proxy connection failed.'),
            ('Connection timed out', 'Connection timed out.'),
            ('The server response timed out', 'Server response timed out.'),
            ('The request timed out', 'Request timed out.'),
            ('Connection failed before an HTTP response', 'Connection failed before an HTTP response.'),
            ('Server returned a redirect', 'Server returned a redirect.'),
            ('Server returned a non-JSON response', 'Server returned a non-JSON response.'),
        )
        reason = next((safe for prefix, safe in safe_prefixes if message.startswith(prefix)),
                      'Request failed; check connection and permissions.')
        if message.startswith('Connection failed (RetryError)'):
            reason = 'Server retry limit reached; no HTTP status available.'
    return APIError(f'QMetry {phase} failed: {reason} No partial metrics were used.')


def _required_string(value, label):
    if not isinstance(value, str) or not value.strip():
        raise APIError(f'QMetry response missing or invalid {label}. No partial metrics were used.')
    return value.strip()


def _identifier(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).strip():
        raise APIError(f'QMetry response missing or invalid {label}. No partial metrics were used.')
    if isinstance(value, int) and value < 1:
        raise APIError(f'QMetry response has invalid {label}. No partial metrics were used.')
    return str(value).strip()


def _named_object(value, label):
    if not isinstance(value, dict):
        raise APIError(f'QMetry response missing or invalid {label}. No partial metrics were used.')
    return _required_string(value.get('name'), label + '.name')


def _cycle_status(item):
    """Read an explicit status name; never infer one from a missing value.

    Vendor 4.14 schema documents an object with a name.  Some installations
    may return the name directly. Both are unambiguous; any other form fails
    without disclosing record values or credentials in the diagnostic.
    """
    if 'status' not in item:
        shape = 'missing'
    else:
        value = item['status']
        if isinstance(value, str):
            if value.strip():
                return value.strip()
            shape = 'empty string'
        elif isinstance(value, dict):
            name = value.get('name')
            if isinstance(name, str) and name.strip():
                return name.strip()
            shape = 'object without a nonempty string name'
        elif value is None:
            shape = 'null'
        else:
            shape = type(value).__name__
    raise APIError(f'QMetry returned an invalid cycle status (shape: {shape}). No partial metrics were used.')


def _names(value, label):
    if value is None:
        return []
    if not isinstance(value, list):
        raise APIError(f'QMetry response has invalid {label}; expected a list.')
    return [_named_object(item, label) for item in value]


def _nested_time(value, key):
    if value is None:
        return ''
    if not isinstance(value, dict):
        raise APIError('QMetry returned an invalid timestamp object.')
    timestamp = value.get(key)
    if timestamp is None:
        return ''
    if not isinstance(timestamp, str):
        raise APIError('QMetry returned an invalid timestamp value.')
    return timestamp


def _result(value):
    return _named_object(value, 'executionResult')


def _case_labels(record):
    """Normalize case labels; None means the API did not provide usable metadata.

    Only an explicit array is considered known.  A missing/null field or an
    invalid array must not be treated as an empty list: doing so would silently
    undercount assignments when a user filters by a test-case label.
    """
    value = record.get('labels')
    if not isinstance(value, list):
        return None
    names = []
    for item in value:
        name = item.get('name') if isinstance(item, dict) else item
        if not isinstance(name, str) or not name.strip():
            return None
        names.append(name.strip())
    return names


def _case_workflow_status(record):
    """Read the test case's workflow status, never its execution result.

    The documented linked-case field is an object with a `name` value. Missing
    or malformed metadata remains unknown, so automation counts are withheld.
    """
    value = record.get('status')
    if not isinstance(value, dict):
        return None
    name = value.get('name')
    return name.strip() if isinstance(name, str) and name.strip() else None


def _case_summary(record):
    value = record.get('summary')
    return value.strip() if isinstance(value, str) and value.strip() else None


def _case_components(record):
    """Read optional case components; distinguish unknown from an empty list."""
    values = record.get('components')
    if not isinstance(values, list):
        return None
    result = []
    for value in values:
        name = value.get('name') if isinstance(value, dict) else None
        if not isinstance(name, str) or not name.strip():
            return None
        result.append(name.strip())
    return result


def _case_updated(record):
    """Read the case update timestamp; it is not an execution timestamp."""
    updated = record.get('updated')
    value = updated.get('updatedOn') if isinstance(updated, dict) else None
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    try:
        parsed = pd.to_datetime(value, errors='coerce', utc=True)
    except (ValueError, TypeError, OverflowError):
        return None
    return None if pd.isna(parsed) else value


def list_project_components(settings, project_id, session=None):
    """Get component names from the 4.14 project-components operation.

    The published 4.14.4 schema describes a ComponentResponse, although the
    operation says it returns all components. Accept a single response, an
    array, or a complete data envelope. Pagination parameters are not in the
    vendor operation; reject incomplete envelopes instead of guessing them.
    """
    if isinstance(project_id, bool) or not isinstance(project_id, int) or project_id <= 0:
        raise APIError('Choose a positive numeric QMetry project ID.')
    adapter = QMetryAdapter(settings, session=session)
    url = settings['base_url'].rstrip('/') + _BASE + f'/projects/{project_id}/components'
    try:
        response = request_json(adapter.session, 'GET', url,
                                timeout=settings.get('timeout', 30),
                                verify=settings.get('verify', True))
    except APIError as exc:
        raise _phase_error('component lookup', exc) from exc
    if isinstance(response, list):
        entries = response
    elif isinstance(response, dict) and isinstance(response.get('data'), list):
        entries = response['data']
        total = response.get('total')
        start = response.get('startAt', 0)
        if (isinstance(start, bool) or not isinstance(start, int) or start != 0 or
                isinstance(total, bool) or not isinstance(total, int) or total != len(entries)):
            raise APIError('QMetry component list is incomplete; enter component names manually.')
    elif isinstance(response, dict) and 'name' in response:
        entries = [response]
    else:
        raise APIError('QMetry returned an unsupported component list; enter component names manually.')
    names = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise APIError('QMetry returned an invalid component; enter component names manually.')
        if entry.get('projectId') is not None and str(entry['projectId']) != str(project_id):
            raise APIError('QMetry returned a component from another project.')
        name = _required_string(entry.get('name'), 'component name')
        names.setdefault(name.casefold(), name)
    return sorted(names.values(), key=str.casefold)


def list_project_labels(settings, project_id, session=None):
    """List project-wide label suggestions without retrieving test-run details.

    The 4.14.4 OpenAPI operation returns a label array. A complete data
    envelope is also accepted, but a partial envelope is rejected instead of
    silently presenting an incomplete result. Project labels may belong to
    assets other than test cases; they are suggestions, not classification.
    """
    if isinstance(project_id, bool) or not isinstance(project_id, int) or project_id <= 0:
        raise APIError('Choose a positive numeric QMetry project ID.')
    adapter = QMetryAdapter(settings, session=session)
    url = settings['base_url'].rstrip('/') + _BASE + f'/projects/{project_id}/labels'
    try:
        response = request_json(adapter.session, 'GET', url,
                                timeout=settings.get('timeout', 30),
                                verify=settings.get('verify', True))
    except APIError as exc:
        raise _phase_error('label lookup', exc) from exc
    if isinstance(response, list):
        entries = response
    elif isinstance(response, dict) and isinstance(response.get('data'), list):
        entries = response['data']
        total = response.get('total')
        start = response.get('startAt', 0)
        if (isinstance(start, bool) or not isinstance(start, int) or start != 0 or
                isinstance(total, bool) or not isinstance(total, int) or total != len(entries)):
            raise APIError('QMetry label list is incomplete; enter labels manually.')
    else:
        raise APIError('QMetry returned an unsupported label list; enter labels manually.')
    names = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise APIError('QMetry returned an invalid label; enter labels manually.')
        if entry.get('projectId') is not None and str(entry['projectId']) != str(project_id):
            raise APIError('QMetry returned a label from another project.')
        name = _required_string(entry.get('name'), 'label name')
        names.setdefault(name.casefold(), name)
    return sorted(names.values(), key=str.casefold)


class QMetryServer414(QMetryAdapter):
    """QTM4J Server/DC 4.14 current snapshot; optional full attempt history.

    project_id is a numeric Jira project ID, not a QMetry cycle key. Track rules
    match case-insensitively on cycle labels OR components. Unknown or ambiguous
    classifications are kept for the processor to warn about, but only cycles
    matching exactly one track are expanded into execution records.
    """
    def __init__(self, settings, project_id, track_config, in_progress_statuses, session=None):
        super().__init__(settings, session=session)
        self._own_session = session is None
        self._thread_local = threading.local()
        self._worker_sessions = []
        self._session_lock = threading.Lock()
        # Only a temporary rate-limit cooldown is shared across run fetches;
        # recovered status values themselves are never kept on the adapter.
        self._status_recovery_blocked_until = 0.0
        if isinstance(project_id, bool) or not isinstance(project_id, int) or project_id <= 0:
            raise APIError('Set QMETRY_PROJECT_ID to the positive numeric Jira project ID in config.py.')
        if not isinstance(track_config, dict) or not track_config:
            raise APIError('Configure track labels or components in TRACK_CONFIG.')
        self.project_id = project_id
        self.track_config = track_config
        if not isinstance(in_progress_statuses, (list, tuple)):
            raise APIError('Configure IN_PROGRESS_STATUSES as a list in config.py.')
        self.statuses = {str(value).strip().casefold() for value in in_progress_statuses if isinstance(value, str) and value.strip()}
        if not self.statuses:
            raise APIError('Configure at least one IN_PROGRESS_STATUSES value.')
        self.include_all_cycle_statuses = settings.get('include_all_cycle_statuses', False)
        if not isinstance(self.include_all_cycle_statuses, bool):
            raise APIError('include_all_cycle_statuses must be True or False.')
        self.page_size = int(settings.get('page_size', 100))
        if not 1 <= self.page_size <= 200:
            raise APIError('QMetry 4.14 page_size must be between 1 and 200.')
        self.base_url = settings['base_url'].rstrip('/') + _BASE
        self.fetch_history = settings.get('fetch_history', False)
        if not isinstance(self.fetch_history, bool):
            raise APIError('QMetry 4.14 fetch_history must be True or False.')
        self.history_workers = int(settings.get('history_workers', 4))
        if not 1 <= self.history_workers <= 8:
            raise APIError('QMetry 4.14 history_workers must be between 1 and 8.')
        if not any(self._criteria(rules) for rules in track_config.values()):
            raise APIError('Add at least one track label or component in TRACK_CONFIG.')

    @staticmethod
    def _criteria(rules):
        if not isinstance(rules, dict):
            raise APIError('Each TRACK_CONFIG entry must be a dictionary.')
        pairs = []
        for kind in ('labels', 'components'):
            entries = rules.get(kind, [])
            if not isinstance(entries, (list, tuple)) or any(not isinstance(item, str) for item in entries):
                raise APIError(f'TRACK_CONFIG {kind} must be a list of strings.')
            pairs.extend((kind, value.strip().casefold()) for value in entries if value.strip())
        return pairs

    def _matched_tracks(self, cycle):
        available = {kind: {str(v).casefold() for v in cycle[kind]} for kind in ('labels', 'components')}
        return [name for name, rules in self.track_config.items()
                if any(value in available[kind] for kind, value in self._criteria(rules))]

    def list_project_components(self):
        """List this project's components without fetching test executions."""
        return list_project_components(self.settings, self.project_id, self.session)

    def _pages_414(self, method, path, *, body=None, fields=None, nested=None, expected_map_id=None, session=None, phase='request'):
        offset, total_seen, fingerprints = 0, None, set()
        while True:
            params = {'startAt': offset, 'maxResults': self.page_size}
            if fields:
                params['fields'] = fields
            kwargs = {'params': params, 'verify': self.settings.get('verify', True)}
            if body is not None:
                kwargs['json'] = body
            try:
                data = request_json(session or self.session, method, self.base_url + path,
                                    timeout=self.settings.get('timeout', 30), **kwargs)
            except APIError as exc:
                raise _phase_error(phase, exc) from exc
            if not isinstance(data, dict):
                raise APIError('QMetry returned an invalid response object; no partial data was used.')
            if expected_map_id is not None and _identifier(data.get('testCycleTestCaseMapId'), 'testCycleTestCaseMapId') != expected_map_id:
                raise APIError('QMetry execution history belongs to a different assignment; no partial data was used.')
            page_obj = data.get(nested) if nested else data
            if not isinstance(page_obj, dict) or not isinstance(page_obj.get('data'), list):
                raise APIError('QMetry returned an invalid paginated data array; no partial data was used.')
            page, start, total = page_obj['data'], page_obj.get('startAt'), page_obj.get('total')
            if isinstance(start, bool) or not isinstance(start, int) or start != offset:
                raise APIError('QMetry returned an unexpected page offset; no partial data was used.')
            if isinstance(total, bool) or not isinstance(total, int) or total < 0:
                raise APIError('QMetry returned an invalid page total; no partial data was used.')
            if total_seen is not None and total != total_seen:
                raise APIError('QMetry data changed during pagination; refresh and retry.')
            total_seen = total
            if not all(isinstance(item, dict) for item in page):
                raise APIError('QMetry returned an invalid record; no partial data was used.')
            if not page:
                if offset < total:
                    raise APIError('QMetry returned an incomplete page; no partial data was used.')
                break
            fingerprint = json.dumps(page, sort_keys=True, ensure_ascii=True)
            if fingerprint in fingerprints:
                raise APIError('QMetry repeated a page; no partial data was used.')
            fingerprints.add(fingerprint)
            yield from page
            offset += len(page)
            if offset > total:
                raise APIError('QMetry returned inconsistent pagination; no partial data was used.')
            if offset == total:
                break
            if offset > 1000000:
                raise APIError('QMetry pagination safety limit exceeded.')

    def _current_cycle_status(self, item, key):
        """Read an explicit, verified status; never infer a missing status.

        First try the documented detail request with fields=key,status. Some
        installations may omit the requested field; when it is absent, retry
        the same documented endpoint without the optional fields parameter.
        Both responses must identify the requested cycle. If status is still
        unavailable, fail closed with only safe response-shape information.
        """
        try:
            return _cycle_status(item)
        except APIError:
            pass

        def safe_shape(record):
            if not isinstance(record, dict):
                return 'non-object'
            if 'status' not in record:
                return 'missing'
            value = record['status']
            if value is None: return 'null'
            if isinstance(value, str): return 'string' if value.strip() else 'empty string'
            if isinstance(value, dict):
                name = value.get('name')
                return 'object with name' if isinstance(name, str) and name.strip() else 'object without a nonempty string name'
            if isinstance(value, bool): return 'boolean'
            if isinstance(value, list): return 'array'
            if isinstance(value, (int, float)): return 'number'
            return 'other'

        def status_field_names(record):
            # Display only conventional identifier-shaped, top-level field
            # names containing 'status', never their values or nested fields.
            if not isinstance(record, dict): return 'none'
            names = sorted(k for k in record if isinstance(k, str)
                           and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}', k)
                           and 'status' in k.casefold())[:12]
            return ', '.join(names) if names else 'none'

        def detail(params):
            try:
                response = request_json(
                    self.session, 'GET',
                    self.base_url + '/testcycles/' + quote(key, safe=''),
                    timeout=self.settings.get('timeout', 30), params=params,
                    verify=self.settings.get('verify', True),
                )
            except APIError as exc:
                raise _phase_error('cycle detail lookup', exc) from exc
            data = response.get('data') if isinstance(response, dict) else None
            if not isinstance(data, dict) or data.get('key') != key:
                raise APIError('QMetry cycle status detail response did not identify the requested cycle. No partial metrics were used.')
            return data

        data = detail({'fields': 'key,status'})
        try:
            return _cycle_status(data)
        except APIError:
            # Some installations return a missing or malformed value when the
            # fields parameter is used but include it in the full response.
            data = detail({})
        try:
            return _cycle_status(data)
        except APIError as exc:
            raise CycleStatusUnavailable(
                f'QMetry cycle status remains unavailable for {_safe_cycle_key(key)}. '
                f'Search status shape: {safe_shape(item)}; detail status shape: {safe_shape(data)}; '
                f'status-related search field names: {status_field_names(item)}; '
                f'status-related detail field names: {status_field_names(data)}. '
                'No partial metrics were used. Ask the QMetry administrator to verify the status field in this run’s API response.'
            ) from exc

    def discover_cycles(self):
        cycles, skipped, seen_keys = [], [], set()
        for item in self._pages_414('POST', '/testcycles/search',
                                    body={'filter': {'projectId': self.project_id}}, fields=_CYCLE_FIELDS,
                                    phase='cycle search'):
            key = _required_string(item.get('key'), 'test cycle key')
            if isinstance(item.get('projectId'), bool) or item.get('projectId') != self.project_id:
                raise APIError(f'QMetry {key} has a missing or unexpected projectId; no partial data was used.')
            if key in seen_keys:
                raise APIError(f'QMetry returned duplicate test cycle {key}; no partial data was used.')
            seen_keys.add(key)
            # A cycle can be excluded only if its scope is actually known.  In
            # particular, a missing status on an unrelated track must not
            # break the whole report, while unknown track metadata must never
            # silently exclude a potentially relevant in-progress cycle.
            metadata_complete = all(field in item for field in ('labels', 'components'))
            if not metadata_complete:
                # A known non-selected workflow status establishes that this
                # cycle is out of scope independently of its track fields.
                status = _cycle_status(item)
                if not self.include_all_cycle_statuses and status.casefold() not in self.statuses:
                    continue
                raise APIError('QMetry omitted requested labels or components; no partial data was used.')
            labels = _names(item['labels'], 'labels')
            components = _names(item['components'], 'components')
            if not self._matched_tracks({'labels': labels, 'components': components}):
                continue
            try:
                status = self._current_cycle_status(item, key)
            except CycleStatusUnavailable:
                # The run is confirmed to match this track but neither search
                # nor detail supplied a usable status. Do not infer it as in
                # progress; exclude only this run and expose the omission.
                skipped.append({'key': _safe_cycle_key(key),
                                'reason': 'QMetry did not provide a usable test-run status.'})
                continue
            if not self.include_all_cycle_statuses and status.casefold() not in self.statuses:
                continue
            count = item.get('testcaseCount')
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise APIError(f'QMetry {key} is missing a valid testcaseCount; no partial data was used.')
            is_automated = item.get('isAutomated')
            if not isinstance(is_automated, bool):
                raise APIError(f'QMetry {key} is missing its Manual/Automated cycle type; no partial data was used.')
            cycle = {'key': key,
                     'summary': _required_string(item.get('summary'), 'cycle summary'),
                     'labels': labels, 'components': components,
                     'status': status,
                     'created': _nested_time(item.get('created'), 'createdOn'),
                     'updated': _nested_time(item.get('updated'), 'updatedOn'),
                     'execution_type': 'Automation' if is_automated else 'Manual',
                     'testcase_count': count}
            cycles.append(cycle)
        return DiscoveredCycles(cycles, skipped)

    def _worker_session(self):
        """Create one requests Session per worker; never share a session across threads."""
        session = getattr(self._thread_local, 'session', None)
        if session is None:
            session = make_session()
            session.headers.update(self.session.headers)
            session.auth = self.session.auth
            self._thread_local.session = session
            with self._session_lock:
                self._worker_sessions.append(session)
        return session

    def _history(self, job):
        (key, case_key, assignment, status, current_id, case_labels,
         case_workflow_status, case_summary, case_components, case_updated) = job
        path = '/testcycles/' + quote(key, safe='') + '/testcases/' + quote(assignment, safe='') + '/executions'
        session = self._worker_session() if self._own_session and self.history_workers > 1 else self.session
        history = list(self._pages_414('GET', path, nested='executions', expected_map_id=assignment, session=session,
                                       phase='execution history'))
        if current_id is None:
            if history:
                raise APIError(f'QMetry {key}/{assignment} has history but no authoritative current execution; no partial data was used.')
            return [{'cycle_key': key, 'case_key': case_key, 'instance_id': assignment,
                     'attempt_id': '', 'status': status, 'executed_at': '', 'is_current': True,
                     'case_labels': case_labels, 'case_workflow_status': case_workflow_status,
                     'case_summary': case_summary, 'case_components': case_components,
                     'case_updated': case_updated}]
        records, seen_attempts, current_count = [], set(), 0
        for attempt in history:
            attempt_id = _identifier(attempt.get('testCaseExecutionId'), 'testCaseExecutionId')
            if attempt_id in seen_attempts:
                raise APIError(f'QMetry {key}/{assignment} returned duplicate execution IDs; no partial data was used.')
            seen_attempts.add(attempt_id)
            attempt_status = _result(attempt.get('executionResult'))
            is_current = attempt_id == current_id
            if is_current:
                current_count += 1
                if attempt_status.casefold() != status.casefold():
                    raise APIError(f'QMetry {key}/{assignment} has conflicting current execution results; refresh and retry.')
            records.append({'cycle_key': key, 'case_key': case_key, 'instance_id': assignment,
                            'attempt_id': attempt_id, 'status': attempt_status,
                            'executed_at': _nested_time(attempt.get('executed'), 'executedOn'),
                            'is_current': is_current, 'case_labels': case_labels,
                            'case_workflow_status': case_workflow_status, 'case_summary': case_summary,
                            'case_components': case_components, 'case_updated': case_updated})
        if current_count != 1:
            raise APIError(f'QMetry {key}/{assignment} history did not include its current execution; no partial data was used.')
        return records

    def _defer_status_recovery(self):
        """Avoid repeating an unavailable optional request on the next run."""
        self._status_recovery_blocked_until = time.monotonic() + 60.0

    def _recover_case_statuses(self, targets):
        """Try bounded project/version batches without inferring unknown status.

        QMetry's documented project search accepts a list of test-case UIDs
        and one version number.  A response is usable only with an explicit
        matching UID, case key, project ID and version.versionNo.  Some server
        versions omit that proof, in which case the status remains unknown.
        The request budget is per fetch, with no persistent adapter cache.
        """
        if time.monotonic() < self._status_recovery_blocked_until:
            return {}
        groups = {}
        for project, version, uid, key in targets:
            if (isinstance(project, bool) or not isinstance(project, int) or project < 1 or
                    isinstance(version, bool) or not isinstance(version, int) or version < 1 or
                    not isinstance(uid, str) or not uid.strip() or len(uid) > 256 or
                    any(ord(c) < 32 or ord(c) == 127 for c in uid) or
                    not isinstance(key, str) or not key.strip()):
                continue
            group = groups.setdefault((project, version), {})
            # Conflicting case keys for one UID cannot be resolved safely.
            group.setdefault(uid, set()).add(key)

        recovered, requests_left = {}, 4
        for (project, version), uid_keys in groups.items():
            unambiguous = {uid: next(iter(keys)) for uid, keys in uid_keys.items() if len(keys) == 1}
            ids = list(unambiguous)
            for start in range(0, len(ids), 200):
                batch = ids[start:start + 200]
                offset, total_seen, entries, fingerprints = 0, None, [], set()
                while True:
                    if requests_left <= 0:
                        return recovered
                    requests_left -= 1
                    try:
                        # Optional recovery must not inherit the normal
                        # session's retry/backoff behavior on HTTP 429.
                        session = self.session
                        temporary = None
                        if self._own_session:
                            temporary = make_session(retries=0)
                            temporary.headers.update(self.session.headers)
                            temporary.auth = self.session.auth
                            temporary.cookies.update(self.session.cookies)
                            session = temporary
                        timeout = self.settings.get('timeout', 30)
                        timeout = min(timeout, 5) if isinstance(timeout, (int, float)) and not isinstance(timeout, bool) and timeout > 0 else 5
                        try:
                            data = request_json(session, 'POST', self.base_url + '/testcases/search',
                                timeout=timeout, verify=self.settings.get('verify', True),
                                params={'startAt': offset, 'maxResults': 200},
                                json={'filter': {'projectId': project, 'versionNo': version, 'id': batch}})
                        finally:
                            if temporary is not None:
                                temporary.close()
                    except APIError:
                        # This lookup is optional. Preserve confirmed linked
                        # data and avoid repeatedly failing on subsequent runs.
                        self._defer_status_recovery()
                        return recovered
                    if not isinstance(data, dict) or not isinstance(data.get('data'), list):
                        self._defer_status_recovery()
                        return recovered
                    page, page_start, total = data['data'], data.get('startAt'), data.get('total')
                    if (isinstance(page_start, bool) or not isinstance(page_start, int) or page_start != offset or
                            isinstance(total, bool) or not isinstance(total, int) or total < 0 or total > len(batch) or
                            (total_seen is not None and total != total_seen) or
                            not all(isinstance(item, dict) for item in page) or offset + len(page) > total):
                        self._defer_status_recovery()
                        return recovered
                    total_seen = total
                    if not page:
                        if offset < total:
                            self._defer_status_recovery()
                            return recovered
                        break
                    fingerprint = json.dumps(page, sort_keys=True, ensure_ascii=True)
                    if fingerprint in fingerprints:
                        self._defer_status_recovery()
                        return recovered
                    fingerprints.add(fingerprint)
                    entries.extend(page)
                    offset += len(page)
                    if offset == total:
                        break
                # Only a complete batch is used. Duplicate UIDs or mismatched
                # metadata are not trusted, even if one row seems plausible.
                by_uid = {}
                for item in entries:
                    uid = item.get('id')
                    if isinstance(uid, str) and uid in unambiguous:
                        by_uid.setdefault(uid, []).append(item)
                # If this server does not provide version metadata at all,
                # further batches cannot establish a safe match either.
                if by_uid and all(not isinstance(item.get('version'), dict) or
                                  'versionNo' not in item['version']
                                  for values in by_uid.values() for item in values):
                    self._defer_status_recovery()
                    return recovered
                for uid, items in by_uid.items():
                    if len(items) != 1:
                        continue
                    item = items[0]
                    version_info = item.get('version')
                    item_project = item.get('projectId')
                    item_version = version_info.get('versionNo') if isinstance(version_info, dict) else None
                    if (item.get('key') != unambiguous[uid] or isinstance(item_project, bool) or
                            not isinstance(item_project, int) or item_project != project or
                            isinstance(item_version, bool) or not isinstance(item_version, int) or item_version != version):
                        continue
                    status = _case_workflow_status(item)
                    if status is not None:
                        recovered[(project, version, uid, unambiguous[uid])] = status
        return recovered

    def fetch(self, cycles):
        attempts, jobs, pending = [], [], {}
        for cycle in cycles:
            if len(self._matched_tracks(cycle)) != 1:
                continue
            key = _required_string(cycle.get('key'), 'test cycle key')
            assignments = set()
            path = '/testcycles/' + quote(key, safe='') + '/testcases/search'
            for item in self._pages_414('POST', path, body={'filter': {'projectId': self.project_id}}, fields=_CASE_FIELDS,
                                        phase='linked test-case search'):
                case_key = _required_string(item.get('key'), 'test case key')
                assignment = _identifier(item.get('testCycleTestCaseMapId'), 'testCycleTestCaseMapId')
                if assignment in assignments:
                    raise APIError(f'QMetry {key} returned duplicate planned assignment IDs; no partial data was used.')
                assignments.add(assignment)
                status = _result(item.get('executionResult'))
                case_labels = _case_labels(item)
                case_workflow_status = _case_workflow_status(item)
                case_summary = _case_summary(item)
                case_components = _case_components(item)
                case_updated = _case_updated(item)
                current_raw = item.get('testCaseExecutionId')
                if current_raw is None:
                    allowed_without_id = ('not run', 'not executed', 'unexecuted', 'not started', 'to do')
                    # The current snapshot can explicitly mark an assignment as
                    # excluded even when there is no execution-attempt ID.
                    # Keep the optional history path strict about missing IDs.
                    if not self.fetch_history:
                        allowed_without_id += ('not applicable', 'deferred')
                    if status.strip().casefold() not in allowed_without_id:
                        raise APIError(f'QMetry {key}/{assignment} has a result but no current execution ID.')
                    current_id = None
                else:
                    current_id = _identifier(current_raw, 'testCaseExecutionId')
                if self.fetch_history:
                    record_index = len(jobs)
                    jobs.append((key, case_key, assignment, status, current_id, case_labels,
                                 case_workflow_status, case_summary, case_components, case_updated))
                else:
                    record_index = len(attempts)
                    # Search already returns the linked assignment's current
                    # execution/result. Count it once without history requests.
                    attempts.append({'cycle_key': key, 'case_key': case_key,
                                     'instance_id': assignment, 'attempt_id': current_id or '',
                                     'status': status, 'executed_at': '', 'is_current': True,
                                     'case_labels': case_labels, 'case_workflow_status': case_workflow_status,
                                     'case_summary': case_summary, 'case_components': case_components,
                                     'case_updated': case_updated})
                raw_case_status = item.get('status')
                status_name = raw_case_status.get('name') if isinstance(raw_case_status, dict) else None
                missing_case_status = (raw_case_status is None or
                    (isinstance(raw_case_status, dict) and
                     (status_name is None or (isinstance(status_name, str) and not status_name.strip()))))
                if case_workflow_status is None and missing_case_status:
                    project, version, uid = item.get('projectId'), item.get('versionNo'), item.get('id')
                    if (isinstance(project, int) and not isinstance(project, bool) and project > 0 and
                            isinstance(version, int) and not isinstance(version, bool) and version > 0 and
                            isinstance(uid, str) and uid.strip()):
                        target = (project, version, uid, case_key)
                        pending.setdefault(target, []).append(('job' if self.fetch_history else 'attempt', record_index))
            expected_count = cycle.get('testcase_count')
            if isinstance(expected_count, bool) or not isinstance(expected_count, int) or expected_count < 0:
                raise APIError(f'QMetry {key} has no valid planned test case count; no partial data was used.')
            if len(assignments) != expected_count:
                raise APIError(f'QMetry {key}: linked case count differs from cycle testcaseCount; check permissions, cross-project links, or refresh.')
        if pending:
            recovered = self._recover_case_statuses(pending)
            for target, value in recovered.items():
                for kind, index in pending[target]:
                    if kind == 'attempt':
                        attempts[index]['case_workflow_status'] = value
                    else:
                        row = list(jobs[index])
                        row[6] = value
                        jobs[index] = tuple(row)
        try:
            # Injected sessions are intentionally serial (test doubles may not
            # be thread-safe). Real requests use a separate session per worker.
            if self._own_session and self.history_workers > 1 and len(jobs) > 1:
                with ThreadPoolExecutor(max_workers=self.history_workers) as pool:
                    for records in pool.map(self._history, jobs):
                        attempts.extend(records)
            else:
                for job in jobs:
                    attempts.extend(self._history(job))
        finally:
            with self._session_lock:
                for session in self._worker_sessions:
                    session.close()
                self._worker_sessions.clear()
            self._thread_local = threading.local()
        return attempts
