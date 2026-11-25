"""Read Jira defects and, when needed, complete customer-impact comments.

Queries are constrained to an explicit project, component or label. Jira
credentials are handled by JiraClient and are never embedded in JQL or logs.
"""
from __future__ import annotations

import copy
import re
from urllib.parse import quote

from jira_client import APIError, _jql_literal, request_json
from defects_logic import customer_impact_match, _is_open


DEFECT_FIELDS = [
    'summary', 'labels', 'components', 'status', 'resolution', 'created',
    'updated', 'priority', 'issuetype', 'comment',
]
_KEY = re.compile(r'^[A-Za-z][A-Za-z0-9_]*-[0-9]+$')
_PROJECT = re.compile(r'^(?:[A-Za-z][A-Za-z0-9_]*|[0-9]+)$')


class DefectSearchResults(list):
    """Issue list with a flag indicating how the component filter was applied."""

    def __init__(self, values=(), *, used_local_component_filter=False):
        super().__init__(values)
        self.used_local_component_filter = used_local_component_filter


def list_defect_components(client, project):
    """List Jira project components; an explicit project key/ID is required."""
    if not isinstance(project, str) or not _PROJECT.fullmatch(project.strip()):
        raise APIError('Enter a Jira project key or numeric ID to load components.')
    result = request_json(client.session, 'GET',
        client.base_url + '/rest/api/2/project/' + quote(project.strip(), safe='') + '/components',
        timeout=client.timeout, verify=client.verify)
    if not isinstance(result, list):
        raise APIError('Jira returned an invalid component list; enter component names manually.')
    names = {}
    for row in result:
        if not isinstance(row, dict) or not isinstance(row.get('name'), str) or not row['name'].strip():
            raise APIError('Jira returned an invalid component name; enter component names manually.')
        value = row['name'].strip()
        names.setdefault(value.casefold(), value)
    return sorted(names.values(), key=str.casefold)


def _terms(values, field):
    if values is None:
        return []
    if not isinstance(values, (tuple, list)):
        raise APIError(f'{field} must be a list of names.')
    result = []
    for value in values:
        literal = _jql_literal(value, field)
        if literal not in result:
            result.append(literal)
    return result


def build_defect_jql(project='', components=None, labels=None, issue_type='Bug'):
    """Build a Jira query: OR within a field, AND across selected fields.

    Blank project searches all accessible projects. An explicit project,
    component or label is always required to prevent an unbounded query.
    """
    if not isinstance(project, str):
        raise APIError('Jira project must be text.')
    components = _terms(components, 'Defect components')
    labels = _terms(labels, 'Defect labels')
    if not project.strip() and not components and not labels:
        raise APIError('Choose a Jira project, component or label before fetching defects.')
    filters = [f'issuetype = {_jql_literal(issue_type, "Defect issue type")}']
    if project.strip():
        filters.insert(0, f'project = {_jql_literal(project, "Jira project")}')
    if components:
        filters.append(f'component IN ({", ".join(components)})')
    if labels:
        filters.append(f'labels IN ({", ".join(labels)})')
    return ' AND '.join(filters) + ' ORDER BY updated DESC'


def _comment_page(value, expected_start=None, expected_total=None):
    """Validate an explicit Jira comment page and return metadata + rows."""
    if not isinstance(value, dict) or not isinstance(value.get('comments'), list):
        raise APIError('Jira comment data is unavailable or invalid; no partial defect report was used.')
    start, total, comments = value.get('startAt'), value.get('total'), value['comments']
    if (isinstance(start, bool) or not isinstance(start, int) or start < 0 or
            isinstance(total, bool) or not isinstance(total, int) or total < 0 or
            start + len(comments) > total or (expected_start is not None and start != expected_start) or
            (expected_total is not None and total != expected_total)):
        raise APIError('Jira returned incomplete or inconsistent comment pagination; retry the defect report.')
    for comment in comments:
        if not isinstance(comment, dict) or not isinstance(comment.get('updated'), str) or not comment['updated'].strip():
            raise APIError('A Jira comment has no valid updated timestamp; no partial defect report was used.')
        if not isinstance(comment.get('id'), (str, int)) or isinstance(comment.get('id'), bool) or not str(comment['id']).strip():
            raise APIError('A Jira comment has no ID; no partial defect report was used.')
    return start, total, comments


def _comments_for_issue(client, issue, *, include_body=False):
    key = issue.get('key')
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise APIError('Jira returned an invalid issue key; no partial defect report was used.')
    fields = issue.get('fields')
    if not isinstance(fields, dict):
        raise APIError('Jira returned a defect without fields; no partial defect report was used.')
    # Search can contain a complete comment page, avoiding an extra request.
    # Some Jira instances omit the field in search results. In that case ask
    # the dedicated issue-comment endpoint instead of treating it as zero.
    if 'comment' not in fields:
        initial = request_json(client.session, 'GET',
            client.base_url + '/rest/api/2/issue/' + quote(key, safe='') + '/comment',
            timeout=client.timeout, verify=client.verify,
            params={'startAt': 0, 'maxResults': client.page_size})
    else:
        initial = fields['comment']
    start, total, comments = _comment_page(initial, expected_start=0)
    records = list(comments)
    seen = {str(comment['id']) for comment in records}
    if len(seen) != len(records):
        raise APIError('Jira returned duplicate comments; no partial defect report was used.')
    while len(records) < total:
        page = request_json(client.session, 'GET',
            client.base_url + '/rest/api/2/issue/' + quote(key, safe='') + '/comment',
            timeout=client.timeout, verify=client.verify,
            params={'startAt': len(records), 'maxResults': client.page_size})
        _, _, rows = _comment_page(page, expected_start=len(records), expected_total=total)
        if not rows:
            raise APIError('Jira returned an incomplete comment page; no partial defect report was used.')
        ids = [str(row['id']) for row in rows]
        if len(ids) != len(set(ids)) or seen.intersection(ids):
            raise APIError('Jira returned duplicate comments; no partial defect report was used.')
        records.extend(rows)
        seen.update(ids)
        if len(records) > 1000000:
            raise APIError('Jira comment pagination safety limit exceeded.')
    # The existing impact-only query does not need text; the open-defect view
    # explicitly requests it. Never copy authors or unrelated comment data.
    return {'startAt': 0, 'total': total,
            'comments': [{'id': str(item['id']), 'updated': item['updated'],
                          **({'body': item.get('body') if isinstance(item.get('body'), str) else None}
                             if include_body else {})} for item in records]}


def hydrate_open_defect_comments(client, issues):
    """Return a copy with complete comment pages for each open/new defect.

    A single inaccessible or incomplete comment collection remains unknown for
    that issue; it must not be treated as empty. Authentication, rate limits,
    and server failures stop the optional enrichment so callers can retain the
    already fetched base report. Closed cases are left unchanged.
    """
    if not isinstance(issues, list):
        raise APIError('Jira defects must be a list.')
    result = copy.deepcopy(issues)
    for issue in result:
        if not isinstance(issue, dict) or not isinstance(issue.get('fields'), dict):
            raise APIError('Jira returned an invalid defect.')
        fields = issue['fields']
        if _is_open(fields.get('status')) is not True:
            continue
        try:
            fields['comment'] = _comments_for_issue(client, issue, include_body=True)
        except APIError as exc:
            if getattr(exc, 'status_code', None) in (401, 429, 500, 502, 503, 504):
                raise
            # Drop a partial embedded page: its latest comment is unknown.
            fields.pop('comment', None)
    return result


def hydrate_customer_impact_comments(client, issues, customer_impact_component):
    """Return a copy with complete comments for the customer-impact component.

    If a selected issue has missing components or inaccessible/inconsistent
    comments, fail rather than silently undercount recent customer impacts.
    """
    if not isinstance(customer_impact_component, str) or not customer_impact_component.strip():
        raise APIError('Provide the exact Jira customer-impact component.')
    if not isinstance(issues, list):
        raise APIError('Jira defects must be a list.')
    result = copy.deepcopy(issues)
    for issue in result:
        if not isinstance(issue, dict) or not isinstance(issue.get('fields'), dict):
            raise APIError('Jira returned an invalid defect; no partial defect report was used.')
        fields = issue['fields']
        matches = customer_impact_match(fields, customer_impact_component)
        if matches is None:
            raise APIError('Jira defect components are unavailable; no partial defect report was used.')
        if matches:
            fields['comment'] = _comments_for_issue(client, issue)
        else:
            # Remove unnecessary comment contents from non-customer-impact defects.
            fields.pop('comment', None)
    return result


def fetch_defects(client, project='', components=None, labels=None, issue_type='Bug',
                  include_comments=False, customer_impact_component=''):
    """Retrieve all matching defects; optionally fetch customer-impact comments.

    Jira may reject the whole JQL when a selected component name does not
    exist in that Jira instance. Retry a still-scoped project/label search and
    match component names against each returned issue when Jira responds 400.
    The fallback never searches all Jira using only the issue type.
    """
    jql = build_defect_jql(project, components, labels, issue_type)
    fields = DEFECT_FIELDS if include_comments else [name for name in DEFECT_FIELDS if name != 'comment']
    used_local_component_filter = False
    try:
        issues = client.search(jql, fields=fields)
    except APIError as exc:
        if (getattr(exc, 'status_code', None) != 400 or not components or
                not (project.strip() or labels)):
            raise
        # Keep all remaining server-side criteria. This also ensures a bad
        # project, label, or issue type still fails rather than being ignored.
        fallback_jql = build_defect_jql(project, None, labels, issue_type)
        issues = client.search(fallback_jql, fields=fields)
        if not isinstance(issues, list):
            raise APIError('Jira returned invalid defects; no partial defect report was used.')
        filtered = []
        for issue in issues:
            fields_value = issue.get('fields') if isinstance(issue, dict) else None
            matches = [customer_impact_match(fields_value, component) for component in components]
            if any(match is None for match in matches):
                raise APIError('Jira defect components are unavailable; no partial defect report was used.')
            if any(matches):
                filtered.append(issue)
        issues = filtered
        used_local_component_filter = True
    if include_comments:
        issues = hydrate_customer_impact_comments(client, issues, customer_impact_component)
    return DefectSearchResults(issues, used_local_component_filter=used_local_component_filter)
