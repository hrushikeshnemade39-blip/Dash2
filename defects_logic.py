"""Classify Jira defects without guessing unavailable reporting data.

Jira search returns issue dictionaries with a ``fields`` object. Comment
recency refers to the updated timestamp on *any* comment, not issue.updated.
The caller must supply every comment before using the recent-impact scope.
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import datetime, timezone
import re
from urllib.parse import quote, urlsplit, urlunsplit


class DefectDataError(ValueError):
    """The requested report cannot be calculated from the supplied data."""


@dataclass(frozen=True)
class DefectReport:
    records: list[dict]
    total: int
    open_count: int | None
    customer_impact_count: int | None
    cutoff: datetime


def six_month_cutoff(now: datetime | None = None) -> datetime:
    """Return the same local day and time six calendar months earlier.

    When that day does not exist, use the last day of the earlier month.
    A timezone-aware clock is required to compare Jira's aware timestamps.
    """
    now = now if now is not None else datetime.now(timezone.utc)
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise DefectDataError('A timezone-aware reporting time is required.')
    index = now.year * 12 + now.month - 1 - 6
    year, month0 = divmod(index, 12)
    month = month0 + 1
    day = min(now.day, calendar.monthrange(year, month)[1])
    return now.replace(year=year, month=month, day=day)


def _jira_time(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        timestamp = datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
    except (ValueError, OverflowError):
        return None
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        return None
    return timestamp


def _labels(value):
    if not isinstance(value, list) or any(not isinstance(label, str) or not label.strip() for label in value):
        return None
    return [label.strip() for label in value]


def _components(value):
    if not isinstance(value, list):
        return None
    result = []
    for component in value:
        if not isinstance(component, dict) or not isinstance(component.get('name'), str) or not component['name'].strip():
            return None
        result.append(component['name'].strip())
    return result


def _is_open(status):
    """Open means exactly the Jira status name Open or New."""
    if not isinstance(status, dict):
        return None
    name = status.get('name')
    if not isinstance(name, str) or not name.strip():
        return None
    return name.strip().casefold() in ('open', 'new')


def has_recent_comment(comment_field, cutoff, now):
    """Return True/False, or None if completeness/timestamps are unknown."""
    if not isinstance(comment_field, dict):
        return None
    comments = comment_field.get('comments')
    total = comment_field.get('total')
    start = comment_field.get('startAt', 0)
    if (not isinstance(comments, list) or isinstance(total, bool) or
            not isinstance(total, int) or total < 0 or total != len(comments) or
            isinstance(start, bool) or start != 0):
        return None
    incomplete = False
    for comment in comments:
        timestamp = _jira_time(comment.get('updated')) if isinstance(comment, dict) else None
        if timestamp is None:
            incomplete = True
        elif cutoff <= timestamp <= now:
            return True
    return None if incomplete else False


def _latest_comment(comment_field):
    """Return (text, updated, count) only from a complete comment collection.

    Jira orders comments by creation, so the latest edit may be on an older
    comment. Missing text stays unknown and malformed dates prevent choosing a
    latest comment; a confirmed empty collection has count zero.
    """
    if not isinstance(comment_field, dict):
        return None, None, None
    comments, total, start = (comment_field.get('comments'), comment_field.get('total'),
                              comment_field.get('startAt', 0))
    if (not isinstance(comments, list) or isinstance(total, bool) or
            not isinstance(total, int) or total < 0 or total != len(comments) or
            isinstance(start, bool) or start != 0):
        return None, None, None
    if total == 0:
        return None, None, 0
    parsed = []
    for comment in comments:
        timestamp = _jira_time(comment.get('updated')) if isinstance(comment, dict) else None
        if timestamp is None:
            return None, None, total
        parsed.append((timestamp, comment))
    _, latest = max(parsed, key=lambda pair: pair[0])
    body = latest.get('body')
    return body if isinstance(body, str) else None, latest['updated'], total


def issue_url(base_url, issue_key):
    """Construct a direct Jira link without accepting an arbitrary URL as key."""
    if not isinstance(issue_key, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*-\d+', issue_key):
        raise DefectDataError('Jira returned an invalid issue key.')
    if not isinstance(base_url, str):
        raise DefectDataError('Configure a valid Jira base URL.')
    parsed = urlsplit(base_url.strip())
    if (parsed.scheme.lower() not in ('http', 'https') or not parsed.hostname or
            parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise DefectDataError('Configure a valid Jira base URL.')
    return urlunsplit((parsed.scheme, parsed.netloc,
                       parsed.path.rstrip('/') + '/browse/' + quote(issue_key, safe='-'), '', ''))


def customer_impact_match(fields, component):
    """Return component membership, or None if source data/config is unknown."""
    if not isinstance(component, str) or not component.strip() or not isinstance(fields, dict):
        return None
    names = _components(fields.get('components'))
    if names is None:
        return None
    wanted = component.strip().casefold()
    return any(name.casefold() == wanted for name in names)


def classify_defects(issues, customer_impact_component, *, now=None, base_url=None):
    """Return one record per issue; unknown values remain None.

    Customer-impact matching is an exact, case-insensitive component comparison.
    All records retain their source components so users can verify the result.
    """
    if customer_impact_component is not None and not isinstance(customer_impact_component, str):
        raise DefectDataError('Select the exact Jira customer-impact component.')
    if not isinstance(issues, list):
        raise DefectDataError('Jira defects are unavailable.')
    now = now if now is not None else datetime.now(timezone.utc)
    cutoff = six_month_cutoff(now)
    records, keys = [], set()
    for issue in issues:
        if not isinstance(issue, dict) or not isinstance(issue.get('fields'), dict):
            raise DefectDataError('Jira returned a defect without its fields.')
        key = issue.get('key')
        if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*-\d+', key):
            raise DefectDataError('Jira returned an invalid issue key.')
        if key.casefold() in keys:
            raise DefectDataError('Jira returned a duplicate defect; refresh before reporting.')
        keys.add(key.casefold())
        fields = issue['fields']
        labels = _labels(fields.get('labels'))
        impact = customer_impact_match(fields, customer_impact_component)
        status = fields.get('status')
        latest_text, latest_updated, comment_count = _latest_comment(fields.get('comment'))
        records.append({
            'key': key,
            'url': issue_url(base_url, key) if base_url is not None else None,
            'summary': fields.get('summary') if isinstance(fields.get('summary'), str) else '',
            'status': status.get('name', '') if isinstance(status, dict) and isinstance(status.get('name', ''), str) else '',
            'is_open': _is_open(status),
            'labels': labels,
            'components': _components(fields.get('components')),
            'customer_impact': impact,
            'recent_comment': has_recent_comment(fields.get('comment'), cutoff, now),
            'latest_comment_text': latest_text,
            'latest_comment_updated': latest_updated,
            'comment_count': comment_count,
            'created': fields.get('created') or '',
            'updated': fields.get('updated') or '',
        })
    return records


def build_defect_report(issues, customer_impact_component, *, recent_customer_impact_only=False,
                        now=None, base_url=None):
    """Compute totals for all defects or only recent-comment impact defects.

    The latter is withheld if any candidate cannot be evaluated completely.
    Open and impact counts are None when their source fields are incomplete.
    """
    now = now if now is not None else datetime.now(timezone.utc)
    cutoff = six_month_cutoff(now)
    if recent_customer_impact_only and (not isinstance(customer_impact_component, str) or not customer_impact_component.strip()):
        raise DefectDataError('Select the exact Jira customer-impact component to report recent customer-impact defects.')
    records = classify_defects(issues, customer_impact_component, now=now, base_url=base_url)
    if recent_customer_impact_only:
        if any(row['customer_impact'] is None or
               (row['customer_impact'] and row['recent_comment'] is None) for row in records):
            raise DefectDataError('Customer-impact components or complete comment timestamps are unavailable; the recent report cannot be calculated.')
        records = [row for row in records if row['customer_impact'] and row['recent_comment']]
    open_count = None if any(row['is_open'] is None for row in records) else sum(row['is_open'] for row in records)
    impact_count = (None if not isinstance(customer_impact_component, str) or not customer_impact_component.strip()
                    or any(row['customer_impact'] is None for row in records)
                    else sum(row['customer_impact'] for row in records))
    return DefectReport(records, len(records), open_count, impact_count, cutoff)
