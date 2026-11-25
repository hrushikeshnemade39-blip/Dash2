"""Jira Server/Data Center search client, with no QMetry field assumptions."""
from __future__ import annotations
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


class APIError(RuntimeError):
    """A safe-to-display connection, authorization, or response error."""

    def __init__(self, message, *, status_code=None):
        super().__init__(message)
        self.status_code = status_code


def _jql_literal(value, setting):
    """Quote a configuration value as a JQL string, not as JQL syntax."""
    if not isinstance(value, str) or not value.strip():
        raise APIError(f'{setting} must contain non-empty strings in config.py.')
    value = value.strip()
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise APIError(f'{setting} must not contain control characters.')
    if value.upper().startswith(('ADD_', 'PASTE_', 'YOUR_')):
        raise APIError(f'Replace the example placeholder in {setting} in config.py.')
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'


def build_cycle_jql(track_config, project, issue_type, statuses):
    """Build a bounded issue search from exact track fields and workflow status.

    Jira's search applies only when the test cycles are searchable Jira issues.
    Values are quoted to prevent configuration being interpreted as JQL syntax.
    """
    project_literal = _jql_literal(project, 'JIRA_PROJECT')
    type_literal = _jql_literal(issue_type, 'JIRA_ISSUE_TYPE')
    if not isinstance(statuses, (list, tuple)) or not statuses:
        raise APIError('Configure at least one IN_PROGRESS_STATUSES value in config.py.')
    status_literals = [_jql_literal(value, 'IN_PROGRESS_STATUSES') for value in statuses]
    if not isinstance(track_config, dict) or not track_config:
        raise APIError('Configure at least one track in TRACK_CONFIG in config.py.')
    values = {'labels': [], 'components': []}
    for name, rules in track_config.items():
        if not isinstance(rules, dict):
            raise APIError(f'TRACK_CONFIG entry {name!r} must be a dictionary.')
        for field in values:
            items = rules.get(field, [])
            if not isinstance(items, (list, tuple)):
                raise APIError(f'TRACK_CONFIG {name!r} {field} must be a list.')
            for item in items:
                literal = _jql_literal(item, f'TRACK_CONFIG {name!r} {field}')
                if literal not in values[field]:
                    values[field].append(literal)
    filters = []
    if values['labels']:
        filters.append('labels IN (' + ', '.join(values['labels']) + ')')
    if values['components']:
        filters.append('component IN (' + ', '.join(values['components']) + ')')
    if not filters:
        raise APIError('Add at least one track label or component in TRACK_CONFIG before searching Jira.')
    return (f'project = {project_literal} AND issuetype = {type_literal} '
            f'AND status IN ({", ".join(status_literals)}) '
            f'AND ({" OR ".join(filters)}) ORDER BY updated DESC')


def make_session(retries=3):
    session = requests.Session()
    retry = Retry(total=retries, connect=retries, read=retries, status=retries,
                  backoff_factor=0.5, status_forcelist=(429, 500, 502, 503, 504),
                  allowed_methods=frozenset(['GET', 'POST']), respect_retry_after_header=True,
                  raise_on_status=False)
    session.mount('https://', HTTPAdapter(max_retries=retry))
    session.mount('http://', HTTPAdapter(max_retries=retry))
    session.headers.update({'Accept': 'application/json'})
    return session


def request_json(session, method, url, timeout=30, **kwargs):
    try:
        response = session.request(method, url, timeout=timeout, allow_redirects=False, **kwargs)
    except requests.exceptions.SSLError as exc:
        raise APIError('TLS connection failed. Check the server certificate and company certificate settings.') from exc
    except requests.exceptions.ProxyError as exc:
        raise APIError('Proxy connection failed. Check your company network and proxy settings.') from exc
    except requests.exceptions.ConnectTimeout as exc:
        raise APIError('Connection timed out before the server responded. Check network access.') from exc
    except requests.exceptions.ReadTimeout as exc:
        raise APIError('The server response timed out. Retry or check server availability.') from exc
    except requests.exceptions.Timeout as exc:
        raise APIError('The request timed out. Check network access and server availability.') from exc
    except requests.exceptions.RetryError as exc:
        # Some externally supplied adapters may still raise this even though
        # make_session returns exhausted HTTP status responses to the caller.
        raise APIError('Server retry limit reached; no HTTP status was available. Retry or contact the administrator.') from exc
    except requests.exceptions.ConnectionError as exc:
        raise APIError('Connection failed before an HTTP response. Check VPN, network, proxy and server availability.') from exc
    except requests.RequestException as exc:
        # Exception text can include credential-bearing URLs or headers.
        raise APIError('The request failed before a usable response. Check network access and server availability.') from exc
    if 300 <= response.status_code < 400:
        raise APIError('Server returned a redirect; configure the final API base URL to protect credentials.',
                       status_code=response.status_code)
    if response.status_code in (401, 403):
        raise APIError(f'HTTP {response.status_code}: authentication or permission denied.',
                       status_code=response.status_code)
    if response.status_code == 429:
        raise APIError('HTTP 429: the server rate limit was reached. Wait before retrying or contact the administrator.',
                       status_code=response.status_code)
    if 500 <= response.status_code <= 599:
        raise APIError(f'HTTP {response.status_code}: the server or gateway returned an error. Retry or contact the administrator.',
                       status_code=response.status_code)
    if response.status_code == 400:
        raise APIError('HTTP 400: the server rejected the request. Check the query, selected values, and endpoint.',
                       status_code=response.status_code)
    if not response.ok:
        raise APIError(f'HTTP {response.status_code}: the server rejected the request. Check the endpoint and permissions.',
                       status_code=response.status_code)
    try:
        return response.json()
    except ValueError as exc:
        raise APIError('Server returned a non-JSON response; check the endpoint and authentication.') from exc


class JiraClient:
    def __init__(self, base_url, token, username='', timeout=30, page_size=100, verify=True, session=None):
        if not base_url or not token or 'PASTE_' in token:
            raise APIError('Configure Jira URL and credentials in config.py.')
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout
        self.page_size = page_size
        self.verify = verify
        self.session = session or make_session()
        if username:
            self.session.auth = (username, token)
        else:
            self.session.headers['Authorization'] = 'Bearer ' + token

    def check_connection(self):
        """Validate the configured Jira identity using a read-only request."""
        data = request_json(self.session, 'GET', self.base_url + '/rest/api/2/myself',
                            timeout=self.timeout, verify=self.verify)
        if not isinstance(data, dict) or not (data.get('key') or data.get('name') or data.get('accountId')):
            raise APIError('Jira returned an unexpected identity response; check authentication and endpoint.')
        if data.get('active') is False:
            raise APIError('Jira returned an inactive user; check the configured account.')
        return True

    def search(self, jql, fields=None):
        if not jql.strip():
            raise APIError('Jira JQL is empty; configure a documented issue type/project filter.')
        fields = fields or ['summary', 'labels', 'components', 'status', 'updated', 'created', 'fixVersions']
        issues, offset, seen_keys = [], 0, set()
        while True:
            payload = {'jql': jql, 'startAt': offset, 'maxResults': self.page_size, 'fields': fields}
            data = request_json(self.session, 'POST', self.base_url + '/rest/api/2/search',
                                timeout=self.timeout, json=payload, verify=self.verify)
            if not isinstance(data, dict) or not isinstance(data.get('issues'), list):
                raise APIError('Invalid Jira search response: expected an issues array.')
            page = data['issues']
            if not page:
                if isinstance(data.get('total'), int) and offset < data['total']:
                    raise APIError('Jira returned an incomplete search page; no partial results were used.')
                break
            if any(not isinstance(item, dict) or not item.get('key') or not isinstance(item.get('fields'), dict) for item in page):
                raise APIError('Jira search returned an issue without a key or fields.')
            page_keys = [issue['key'] for issue in page]
            if len(set(page_keys)) != len(page_keys) or any(key in seen_keys for key in page_keys):
                raise APIError('Jira pagination returned duplicate issues; no partial results were used.')
            seen_keys.update(page_keys)
            issues.extend(page)
            offset += len(page)
            total = data.get('total')
            if isinstance(total, int) and offset >= total:
                break
            # If total is absent, continue until an empty page, not a short page.
            if offset > 1000000:
                raise APIError('Jira pagination safety limit exceeded.')
        if len({issue['key'] for issue in issues}) != len(issues):
            raise APIError('Jira pagination returned duplicate issues; retry refresh to avoid inconsistent results.')
        return issues

    def discover_cycles(self, jql):
        result = []
        for issue in self.search(jql):
            fields = issue['fields']
            result.append({'key': issue['key'], 'summary': fields.get('summary') or '',
                           'labels': fields.get('labels') or [],
                           'components': [c.get('name', '') for c in (fields.get('components') or []) if isinstance(c, dict)],
                           'status': (fields.get('status') or {}).get('name', ''),
                           'created': fields.get('created') or '', 'updated': fields.get('updated') or '',
                           'release': ', '.join(v.get('name', '') for v in (fields.get('fixVersions') or []) if isinstance(v, dict) and v.get('name'))})
        return result



