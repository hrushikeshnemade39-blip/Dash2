"""Version-specific QMetry read adapter, configured from vendor API documentation.
No proprietary endpoint or response schema is assumed by this module.
"""
from __future__ import annotations
from urllib.parse import quote
from jira_client import APIError, make_session, request_json


def _get(obj, path, default=None):
    if path == '$': return obj
    value = obj
    for part in str(path).split('.'):
        if not isinstance(value, dict) or part not in value: return default
        value = value[part]
    return value


def _substitute(value, cycle_key):
    if isinstance(value, str): return value.replace('{cycle_key}', cycle_key)
    if isinstance(value, list): return [_substitute(x, cycle_key) for x in value]
    if isinstance(value, dict): return {k: _substitute(v, cycle_key) for k, v in value.items()}
    return value


class QMetryAdapter:
    def __init__(self, settings, session=None):
        self.settings = dict(settings)
        self.session = session or make_session()
        s = self.settings
        missing = [k for k in ('base_url', 'api_key', 'auth_header') if not s.get(k)]
        if missing or 'PASTE_' in str(s.get('api_key', '')):
            raise APIError('QMetry adapter is not configured. Obtain the installed version API collection and configure ' + ', '.join(missing or ['api_key']) + ' in config.py.')
        # Some QMetry Server/DC versions require both an Open API key and a
        # separate Jira bearer PAT. The latter is optional to preserve support
        # for installations that use only one documented authentication header.
        jira_token = s.get('jira_token')
        if jira_token is not None:
            if not isinstance(jira_token, str) or not jira_token.strip() or 'PASTE_' in jira_token:
                raise APIError('Configure JIRA_API_TOKEN for QMetry Jira authorization in config.py.')
            if str(s['auth_header']).casefold() == 'authorization':
                raise APIError('QMetry API key and Jira token need separate header names; check QMETRY_SETTINGS auth_header.')
        self.session.headers[s['auth_header']] = s.get('auth_prefix', '') + s['api_key']
        if jira_token is not None:
            self.session.headers['Authorization'] = 'Bearer ' + jira_token.strip()

    def _pages(self, spec, cycle_key=''):
        required = ('endpoint_template', 'items_path', 'offset_param', 'limit_param')
        missing = [k for k in required if not spec.get(k)]
        if missing:
            raise APIError('QMetry endpoint is not configured: missing ' + ', '.join(missing) + '. Obtain the installed-version API documentation.')
        endpoint = spec['endpoint_template']
        if endpoint.startswith(('http://', 'https://', '//')):
            raise APIError('QMetry endpoint_template must be a path under base_url.')
        endpoint = endpoint.replace('{cycle_key}', quote(str(cycle_key), safe=''))
        url = self.settings['base_url'].rstrip('/') + '/' + endpoint.lstrip('/')
        method = spec.get('method', 'GET').upper()
        location = spec.get('pagination_location', 'params')
        if method not in ('GET', 'POST') or location not in ('params', 'json') or (location == 'json' and method != 'POST'):
            raise APIError('QMetry pagination requires GET/POST and params, or POST and json.')
        page_size = int(spec.get('page_size', 100))
        if page_size <= 0: raise APIError('QMetry page_size must be positive.')
        offset, rows, seen_pages = 0, [], set()
        while True:
            paging = {spec['offset_param']: offset, spec['limit_param']: page_size}
            params = _substitute(dict(spec.get('params', {})), str(cycle_key))
            body = _substitute(dict(spec.get('body', {})), str(cycle_key))
            (params if location == 'params' else body).update(paging)
            kwargs = {'verify': self.settings.get('verify', True), 'params': params}
            if body: kwargs['json'] = body
            data = request_json(self.session, method, url, timeout=self.settings.get('timeout', 30), **kwargs)
            page = _get(data, spec['items_path'])
            if not isinstance(page, list): raise APIError('QMetry items_path does not resolve to an array; check API schema.')
            total = _get(data, spec['total_path']) if spec.get('total_path') else None
            if spec.get('total_path') and (isinstance(total, bool) or not isinstance(total, int) or total < 0):
                raise APIError('QMetry total_path must resolve to a non-negative integer.')
            if not page:
                if total is not None and offset < total: raise APIError('QMetry returned an incomplete page; no partial data was used.')
                break
            # Include full page content to detect a server ignoring pagination.
            signature = repr(page)
            if signature in seen_pages: raise APIError('QMetry repeated a page; check pagination settings.')
            seen_pages.add(signature)
            if not all(isinstance(item, dict) for item in page): raise APIError('QMetry response record is not an object.')
            rows.extend(page)
            offset += len(page)
            if total is not None and offset >= total:
                if offset > total: raise APIError('QMetry returned an inconsistent page total.')
                break
            if offset > 1000000: raise APIError('QMetry pagination safety limit exceeded.')
        return rows

    @staticmethod
    def _mapping(spec, required):
        mapping = spec.get('field_map', {})
        missing = [field for field in required if not mapping.get(field)]
        if missing: raise APIError('QMetry field_map missing: ' + ', '.join(missing))
        return mapping

    def discover_cycles(self):
        """Retrieve cycles using the separately configured QMetry cycle list endpoint."""
        spec = self.settings.get('cycle_list', {})
        mapping = self._mapping(spec, ('key', 'summary', 'status', 'labels', 'components', 'created', 'updated'))
        records = []
        for item in self._pages(spec):
            record = {name: _get(item, path) for name, path in mapping.items()}
            # An explicitly configured type mapping must resolve to a value.
            # Do not silently fall back to summary keywords on a bad mapping.
            if mapping.get('execution_type') and (not isinstance(record.get('execution_type'), str) or not record['execution_type'].strip()):
                raise APIError('QMetry cycle execution_type mapping must resolve to a non-empty text value; check API schema.')
            for name in ('key', 'summary', 'status'):
                if record.get(name) is None or str(record[name]).strip() == '':
                    raise APIError('QMetry cycle response missing ' + name + '; check field mappings.')
                record[name] = str(record[name])
            for name in ('labels', 'components'):
                value = record.get(name)
                if value is None: value = []
                if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
                    raise APIError('QMetry cycle ' + name + ' must map to a list of strings.')
                record[name] = value
            record['created'] = record.get('created') or ''
            record['updated'] = record.get('updated') or ''
            records.append(record)
        if len({r['key'] for r in records}) != len(records): raise APIError('QMetry cycle list returned duplicate keys.')
        return records

    def fetch(self, cycles):
        """Read planned instances and their history; missing planned rows would corrupt metrics."""
        s = self.settings
        spec = s.get('executions', s)  # top-level specification remains supported
        if s.get('includes_planned_unexecuted') is not True:
            raise APIError('QMetry disabled: verify the endpoint includes every planned assignment including unexecuted assignments, then set includes_planned_unexecuted=True.')
        if '{cycle_key}' not in repr((spec.get('endpoint_template', ''), spec.get('params', {}), spec.get('body', {}))):
            raise APIError('QMetry execution endpoint, params, or body must contain {cycle_key}.')
        mapping = self._mapping(spec, ('case_key', 'instance_id', 'attempt_id', 'status', 'executed_at'))
        records = []
        for cycle in cycles:
            cycle_key = cycle.get('key')
            if not cycle_key: raise APIError('Cycle has no key; cannot request executions.')
            for item in self._pages(spec, cycle_key):
                record = {name: _get(item, path) for name, path in mapping.items()}
                record['cycle_key'] = cycle_key
                for name in ('case_key', 'instance_id', 'status'):
                    if record.get(name) is None or str(record[name]).strip() == '':
                        raise APIError(f'QMetry {cycle_key}: missing {name}; check field mappings.')
                    record[name] = str(record[name])
                record['attempt_id'] = str(record['attempt_id']) if record.get('attempt_id') is not None else ''
                record['executed_at'] = record.get('executed_at') or ''
                records.append(record)
        return records

