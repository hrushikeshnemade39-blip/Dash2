"""Interactive Jira defect reporting for the selected component/label scope."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import pandas as pd
import streamlit as st

import config
import report_config
from defects_client import fetch_defects, list_defect_components, build_defect_jql, hydrate_open_defect_comments
from defects_logic import build_defect_report
from jira_client import JiraClient
from snapshot_cache import SnapshotCache


@st.cache_resource
def _cache(ttl):
    return SnapshotCache(ttl_seconds=ttl)


def _client():
    return JiraClient(config.JIRA_BASE_URL, config.JIRA_API_TOKEN,
                      username=config.JIRA_USERNAME, timeout=config.HTTP_TIMEOUT,
                      page_size=config.JIRA_PAGE_SIZE, verify=config.VERIFY_TLS)


def _mock_issues(project, components, labels):
    """Small synthetic dataset; never contacts Jira."""
    now = datetime.now(timezone.utc)
    def issue(number, status, case_labels, impact, age):
        timestamp = (now - timedelta(days=age)).isoformat()
        components = ['Demo Component', 'XLE Device', 'BBS_XLE']
        if impact:
            components.append('Customer Impact')
        return {'key': f'DEMO-{number}', 'fields': {
            'summary': f'Example defect {number}',
            'status': {'name': status}, 'labels': case_labels,
            'components': [{'name': name} for name in components], 'created': timestamp, 'updated': timestamp,
            'comment': {'startAt': 0, 'total': 1,
                        'comments': [{'id': str(number), 'updated': timestamp,
                                      'body': f'Example comment for defect {number}'}]}}}
    issues = [issue(1, 'Open', ['demo'], True, 10),
              issue(2, 'New', ['demo'], False, 220),
              issue(3, 'Done', [], True, 220)]
    def matches(values, selected):
        return not selected or bool({x.casefold() for x in values} & {x.casefold() for x in selected})
    if project and project.casefold() != 'demo':
        return []
    return [issue for issue in issues
            if matches([c['name'] for c in issue['fields']['components']], components)
            and matches(issue['fields']['labels'], labels)]


def _safe_csv(frame):
    safe = frame.copy()
    for column in safe.columns:
        safe[column] = safe[column].map(
            lambda value: "'" + value if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@')) else value)
    return safe.to_csv(index=False).encode('utf-8-sig')


def _open_impact_count(records, component, period):
    """Count open impact defects; unknown qualifying fields remain unknown."""
    if not isinstance(component, str) or not component.strip():
        return None
    count = 0
    for row in records:
        if row['is_open'] is False or row['customer_impact'] is False:
            continue
        if row['is_open'] is None or row['customer_impact'] is None:
            return None
        if period != 'All comments':
            recent = row['recent_comment']
            if recent is None:
                return None
            if recent != (period == 'Updated in last 6 months'):
                continue
        count += 1
    return count


def _profile_component_options():
    """Offer known track component names without copying execution selections."""
    configured = getattr(config, 'TRACK_REPORT_PROFILES', {})
    names = {}
    for profiles in (report_config.TRACK_PROFILES, configured):
        if not isinstance(profiles, dict):
            continue
        for tracks in profiles.values():
            if not isinstance(tracks, dict):
                continue
            for profile in tracks.values():
                if not isinstance(profile, dict):
                    continue
                components = profile.get('components', [])
                if isinstance(components, (list, tuple, set)):
                    for value in components:
                        if isinstance(value, str) and value.strip():
                            name = value.strip()
                            if name.casefold() == 'customer impact':
                                continue
                            names.setdefault(name.casefold(), name)
    return sorted(names.values(), key=str.casefold)


_ALL_TRACKS = 'All Tracks'
_CBRV2_GROUP = 'CBrv2'


def _track_profiles():
    """Use the same effective track profiles as the execution dashboard."""
    profiles = getattr(config, 'TRACK_REPORT_PROFILES', report_config.TRACK_PROFILES)
    return profiles if isinstance(profiles, dict) else {}


def _scope_components(profiles, group, track):
    """Return distinct configured components for one scope, never impact tags."""
    if group == _ALL_TRACKS:
        groups = profiles.values()
    else:
        groups = [profiles.get(group, {})]
    names = {}
    for tracks in groups:
        if not isinstance(tracks, dict):
            continue
        # All CBrv2 subtracks use the same component scope for defects.
        selected = tracks.values() if (track == _ALL_TRACKS or
                                      (group == _CBRV2_GROUP and track == _CBRV2_GROUP)) else [tracks.get(track, {})]
        for profile in selected:
            if not isinstance(profile, dict):
                continue
            components = profile.get('components', [])
            if not isinstance(components, (list, tuple, set)):
                continue
            for value in components:
                if isinstance(value, str) and value.strip():
                    name = value.strip()
                    if name.casefold() != 'customer impact':
                        names.setdefault(name.casefold(), name)
    return sorted(names.values(), key=str.casefold)


def render():
    st.title('Defects Dashboard')
    st.caption('Jira defects matching the selected project, components and labels')
    if config.MOCK_MODE:
        st.warning('Mock mode: these are example defects, not Jira data.')

    with st.sidebar:
        st.header('Defect filters')
        profiles = _track_profiles()
        group_options = [_ALL_TRACKS] + [name for name in profiles if isinstance(name, str) and name != _ALL_TRACKS]
        if st.session_state.get('defect_track_group') not in group_options:
            st.session_state['defect_track_group'] = _ALL_TRACKS
        group = st.selectbox('Track group', group_options, key='defect_track_group')
        track_options = [_CBRV2_GROUP] if group == _CBRV2_GROUP else [_ALL_TRACKS]
        if group not in (_ALL_TRACKS, _CBRV2_GROUP) and isinstance(profiles.get(group), dict):
            track_options += [name for name in profiles[group] if isinstance(name, str) and name != _ALL_TRACKS]
        if st.session_state.get('defect_track') not in track_options:
            st.session_state['defect_track'] = track_options[0]
        track = st.selectbox('Track', track_options, key='defect_track', disabled=group in (_ALL_TRACKS, _CBRV2_GROUP))
        selected_scope = (group, track)
        previous_scope = st.session_state.get('defect_last_track_scope')
        # Upgrade an active session from any former CBrv2 subtrack to the
        # shared scope without wiping a manually adjusted component selection.
        if group == _CBRV2_GROUP and isinstance(previous_scope, tuple) and previous_scope and previous_scope[0] == _CBRV2_GROUP:
            previous_scope = selected_scope
        default_components = _scope_components(profiles, group, track)
        if previous_scope is None:
            st.session_state.setdefault('defect_components', default_components)
        elif previous_scope != selected_scope:
            st.session_state['defect_components'] = default_components
        st.session_state['defect_last_track_scope'] = selected_scope
        st.caption('Tracks that share components can show overlapping defects.')
        default_project = getattr(config, 'DEFECT_JIRA_PROJECT', 'PELB') or 'PELB'
        st.session_state.setdefault('defect_project', default_project)
        project = st.text_input('Jira project key (optional)', key='defect_project', placeholder='e.g. PELB')
        st.session_state.setdefault('defect_issue_type', 'Bug')
        issue_type = st.text_input('Jira issue type', key='defect_issue_type')
        if st.button('Load Jira project components', width='stretch'):
            try:
                if config.MOCK_MODE:
                    options = ['Demo Component']
                else:
                    with st.spinner('Loading Jira components...'):
                        options = list_defect_components(_client(), project)
                st.session_state['defect_component_options'] = options
                st.session_state['defect_options_project'] = project.strip().casefold()
            except Exception as exc:
                st.warning(f'Could not load components: {exc}. You can type a component.')
        # Defect scope is independent of execution; components can be edited.
        components_saved = st.session_state.get('defect_components', [])
        options = st.session_state.get('defect_component_options', []) if st.session_state.get('defect_options_project') == project.strip().casefold() else []
        options = sorted(set(options) | set(components_saved) | set(_profile_component_options()), key=str.casefold)
        components = st.multiselect('Defect components', options, key='defect_components',
                                    accept_new_options=True, placeholder='Type a component and press Enter')
        label_values = st.session_state.get('defect_labels', [])
        label_options = sorted(set(st.session_state.get('defect_label_options', [])) | set(label_values), key=str.casefold)
        labels = st.multiselect('Defect labels', label_options, key='defect_labels',
                                accept_new_options=True, placeholder='Type a label and press Enter')
        st.caption('Multiple choices within a field use OR; selecting both components and labels requires a match in each field.')
        st.session_state.setdefault('defect_impact_component', 'Customer Impact')
        impact_component = st.text_input('Customer-impact component', key='defect_impact_component')
        periods = ['Updated in last 6 months', 'Not updated in last 6 months']
        if st.session_state.get('defect_period') not in periods:
            st.session_state['defect_period'] = 'Updated in last 6 months'
        mode = st.radio('Comment update period', periods, key='defect_period')
        st.caption('This filters the open-defect views and customer-impact open count. Total and open counts include all matching defects.')
        fetch = st.button('Fetch defects', type='primary', width='stretch')
        force = st.button('Refresh defects from Jira', width='stretch')

    identity = {'project': project.strip(), 'track_group': group, 'track': track,
                'components': list(components), 'labels': list(labels),
                'issue_type': issue_type.strip(), 'impact_component': impact_component.strip(),
                'mock': bool(config.MOCK_MODE), 'base_url': config.JIRA_BASE_URL,
                'token': config.JIRA_API_TOKEN, 'username': config.JIRA_USERNAME,
                'verify': config.VERIFY_TLS, 'page_size': config.JIRA_PAGE_SIZE, 'timeout': config.HTTP_TIMEOUT}
    # Store only an opaque digest in session state, never credentials.
    fingerprint = SnapshotCache._key('defects-session', identity)
    base_identity = {key: value for key, value in identity.items() if key != 'impact_component'}
    base_fingerprint = SnapshotCache._key('defects-base-session', base_identity)
    cache = _cache(config.CACHE_TTL_SECONDS)
    if fetch or force:
        try:
            if group != _ALL_TRACKS and not components:
                raise ValueError('Select at least one component for the selected track before fetching defects.')
            build_defect_jql(project, components, labels, issue_type)
            if force:
                cache.clear()
            def load_base():
                if config.MOCK_MODE:
                    return _mock_issues(project.strip(), components, labels)
                return fetch_defects(_client(), project.strip(), components, labels, issue_type.strip())
            with st.spinner('Fetching Jira defects and latest comments for open defects...'):
                base_snapshot = cache.get_or_load('jira-defects-base', base_identity, load_base)
                st.session_state['defect_snapshot'] = base_snapshot
                st.session_state['defect_base_fingerprint'] = base_fingerprint
                st.session_state.pop('defect_fingerprint', None)
                def load_open_comments():
                    if config.MOCK_MODE:
                        return base_snapshot.value
                    return hydrate_open_defect_comments(_client(), base_snapshot.value)
                comment_identity = {**base_identity, 'source_fetched_at': base_snapshot.fetched_at}
                snapshot = cache.get_or_load('jira-defects-open-comments', comment_identity, load_open_comments)
            st.session_state['defect_snapshot'] = snapshot
            st.session_state['defect_fingerprint'] = fingerprint
            st.session_state['defect_base_fingerprint'] = base_fingerprint
            discovered = {label for issue in snapshot.value for label in (issue.get('fields', {}).get('labels') or []) if isinstance(label, str)}
            st.session_state['defect_label_options'] = sorted(discovered, key=str.casefold)
        except Exception as exc:
            st.session_state.pop('defect_fingerprint', None)
            if st.session_state.get('defect_base_fingerprint') != base_fingerprint:
                st.session_state.pop('defect_snapshot', None)
                st.session_state.pop('defect_base_fingerprint', None)
                st.error(f'Could not load defects: {exc}')
            else:
                st.warning(f'Could not load open-defect comments: {exc}. Comment-dependent values are N/A.')

    snapshot = st.session_state.get('defect_snapshot')
    if snapshot is None or st.session_state.get('defect_base_fingerprint') != base_fingerprint:
        st.info('Choose a project, component or label, then select Fetch defects.')
        return
    search = st.text_input('Search defect summary', key='defect_summary_search',
                           placeholder='Type part of a summary')
    st.caption('Summary search filters the counts, defect list and CSV.')
    query = search.strip().casefold()
    try:
        report_time = datetime.now(timezone.utc)
        all_report = build_defect_report(snapshot.value, impact_component.strip(), now=report_time, base_url=config.JIRA_BASE_URL)
        if query:
            matching_keys = {row['key'] for row in all_report.records if query in row['summary'].casefold()}
            matching_issues = [issue for issue in snapshot.value if issue['key'] in matching_keys]
            all_report = build_defect_report(matching_issues, impact_component.strip(), now=report_time, base_url=config.JIRA_BASE_URL)
    except Exception as exc:
        st.error(f'Defect report could not be calculated: {exc}')
        return
    impact_count = _open_impact_count(all_report.records, impact_component, mode)
    st.caption(f'Last fetched (UTC): {snapshot.fetched_at}' + (' · cached' if snapshot.from_cache else ''))
    if getattr(snapshot.value, 'used_local_component_filter', False):
        st.caption('Jira rejected the component search; the selected components were matched against the returned defects instead.')
    try:
        if (report_time - datetime.fromisoformat(snapshot.fetched_at)).total_seconds() > config.CACHE_TTL_SECONDS:
            st.warning('This snapshot is older than the cache period. Refresh defects for current Jira data.')
    except (TypeError, ValueError):
        st.warning('The snapshot age is unavailable; refresh before reporting.')
    a, b, c = st.columns(3)
    a.metric('Total defects', f'{all_report.total:,}', border=True)
    b.metric('Open defects', 'N/A' if all_report.open_count is None else f'{all_report.open_count:,}', border=True)
    c.metric('Customer-impact open defects', 'N/A' if impact_count is None else f'{impact_count:,}', border=True)
    st.caption('Open defects have Jira status Open or New. The customer-impact component is matched exactly, ignoring case.')
    st.caption('Latest comments are loaded for open defects and included in the CSV download.')
    if mode != 'All comments':
        st.caption(f'Six-month cutoff: {all_report.cutoff.date().isoformat()} UTC. No comments counts as not updated.')

    views = ['Open customer-impact defects', 'Open defects', 'Open defects without customer impact']
    if st.session_state.get('defect_table_view') not in views:
        st.session_state['defect_table_view'] = views[0]
    view = st.radio('Show defects', views,
                    horizontal=True, key='defect_table_view')
    records = all_report.records
    records = [row for row in records if row['is_open'] is True]
    if view == 'Open customer-impact defects':
        records = [row for row in records if row['customer_impact'] is True]
    elif view == 'Open defects without customer impact':
        records = [row for row in records if row['customer_impact'] is False]
    if mode != 'All comments':
        wanted_recent = mode == 'Updated in last 6 months'
        unknown = sum(row['recent_comment'] is None for row in records)
        records = [row for row in records if row['recent_comment'] is None or row['recent_comment'] is wanted_recent]
        if unknown:
            st.caption(f'{unknown:,} open defect(s) have unavailable comment dates and are shown as N/A.')
    def latest_value(row, key):
        value = row.get(key)
        if isinstance(value, str) and value:
            return value
        return 'No comments' if row.get('comment_count') == 0 else 'N/A'

    table = pd.DataFrame([{
        'Issue key': row['key'], 'Jira issue': row['url'], 'Summary': row['summary'],
        'Status': row['status'], 'Customer impact': ('N/A' if row['customer_impact'] is None else ('Yes' if row['customer_impact'] else 'No')),
        'Latest comment': latest_value(row, 'latest_comment_text'),
        'Latest comment updated': latest_value(row, 'latest_comment_updated'),
        'Comment updated in last 6 months': ('N/A' if row['recent_comment'] is None else ('Yes' if row['recent_comment'] else 'No')),
        'Components': ', '.join(row['components']) if row['components'] is not None else 'N/A',
        'Labels': ', '.join(row['labels']) if row['labels'] is not None else 'N/A',
        'Created': row['created'], 'Updated': row['updated'],
    } for row in records], columns=['Issue key', 'Jira issue', 'Summary', 'Status', 'Customer impact', 'Latest comment', 'Latest comment updated', 'Comment updated in last 6 months', 'Components', 'Labels', 'Created', 'Updated'])
    st.dataframe(table.drop(columns=['Issue key']), hide_index=True, width='stretch',
                 column_config={'Jira issue': st.column_config.LinkColumn('Jira issue', display_text=r'/browse/([^/?#]+)$')},
                 alt='Jira defects and links')
    st.download_button('Download displayed defects CSV', _safe_csv(table), file_name='jira_defects.csv',
                       mime='text/csv', width='content')
