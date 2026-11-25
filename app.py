"""QMetry dashboard: discover runs, then report only explicitly selected runs."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import pandas as pd
import streamlit as st

import config
import report_config
from data_processor import CYCLE_COLUMNS, CURRENT_COLUMNS, case_label_options
from filter_presets import PresetError, load_presets, save_preset
from jira_client import JiraClient
from qmetry_v414_client import list_project_components
from track_selection import build_selection_track_config
from snapshot_cache import CachedQMetrySnapshots, MockSnapshotAdapter
from reporting_scope import ReportingScopeError, apply_reporting_scope
from report_aggregation import calculate_scope_report, grouped_breakdown
from darius_excel import ReportError, build_darius_workbook

st.set_page_config(page_title='QA Execution Dashboard', page_icon=':material/monitoring:', layout='wide')

# Streamlit normally drops the value of a widget when it is not rendered.
# Keep execution controls in separate state while the defects page is active;
# the loaded runs and their selected IDs already live in non-widget state.
_EXECUTION_WIDGET_KEYS = (
    'preset_select', 'filter_group', 'filter_track', 'filter_components',
    'filter_only_in_progress', 'filter_sanity_labels', 'filter_regression_labels',
    'run_search', 'run_list_labels', 'run_list_components', 'run_list_status',
)
_DEFECT_WIDGET_KEYS = (
    'defect_project', 'defect_issue_type', 'defect_track_group', 'defect_track', 'defect_components', 'defect_labels',
    'defect_impact_label', 'defect_impact_component', 'defect_period', 'defect_table_view', 'defect_summary_search',
)


def _dashboard_changed():
    if st.session_state.get('dashboard_view') == 'Defects dashboard':
        st.session_state['_execution_widget_snapshot'] = {
            key: st.session_state[key] for key in _EXECUTION_WIDGET_KEYS
            if key in st.session_state
        }
        for key, value in st.session_state.get('_defect_widget_snapshot', {}).items():
            st.session_state[key] = value
    else:
        st.session_state['_defect_widget_snapshot'] = {
            key: st.session_state[key] for key in _DEFECT_WIDGET_KEYS
            if key in st.session_state
        }
        for key, value in st.session_state.get('_execution_widget_snapshot', {}).items():
            st.session_state[key] = value
        # The editor's internal edit state is discarded while it is hidden.
        # Recreate its baseline from the authoritative selected run IDs.
        st.session_state.pop('run_grid_signature', None)


dashboard_view = st.sidebar.radio('Dashboard', ('Execution count dashboard', 'Defects dashboard'),
                                  key='dashboard_view', on_change=_dashboard_changed)
if dashboard_view == 'Defects dashboard':
    from defects_dashboard import render
    render()
    st.stop()

PRESET_FILE = Path(__file__).resolve().parent / '.qa_dashboard_filters.json'
MOCK_COMPONENTS = {'XLE':'XLE Device', 'XFi':'XFi Device', 'MAPT':'Demo MAPT', 'BBS':'Demo BBS'}


def profile_config():
    """Allow a local config override while keeping the distributed examples separate."""
    return getattr(config, 'TRACK_REPORT_PROFILES', report_config.TRACK_PROFILES)


def make_rules(group, track, components, profiles):
    configured = getattr(config, 'TRACK_CONFIG', {}).get(track, {})
    hierarchy = {name: tuple(tracks) for name, tracks in profiles.items()}
    return build_selection_track_config(group, track, list(components), hierarchy=hierarchy,
        manual_keywords=configured.get('manual_keywords'),
        automation_keywords=configured.get('automation_keywords'))


@st.cache_resource
def snapshot_service(ttl_seconds, mock_mode):
    factory = MockSnapshotAdapter if mock_mode else None
    if factory:
        return CachedQMetrySnapshots(ttl_seconds=ttl_seconds, adapter_factory=factory)
    return CachedQMetrySnapshots(ttl_seconds=ttl_seconds)


def text_options(values):
    return sorted({str(v) for v in values if v is not None and str(v).strip() and str(v) != 'nan'}, key=str.casefold)


def available(values, selected):
    return text_options(list(values) + list(selected))


def merge_labels(required, additional):
    """Keep required labels while retaining user-added labels, ignoring case."""
    result, seen = [], set()
    for value in list(required) + list(additional):
        normalized = value.strip().casefold()
        if normalized not in seen:
            seen.add(normalized)
            result.append(value)
    return result


def merge_label_rules(required, additional):
    return {name: merge_labels(required.get(name, []), additional.get(name, []))
            for name in dict.fromkeys([*required, *additional])}


def readable(frame):
    output = frame.copy()
    for col in output.columns:
        if output[col].dtype == 'object':
            output[col] = output[col].map(lambda x: ', '.join(map(str, x)) if isinstance(x, (list, tuple, set)) else x)
    return output


def csv_safe(frame):
    result = readable(frame)
    for col in result.select_dtypes(include=['object', 'string']).columns:
        result[col] = result[col].map(lambda x: "'" + x if isinstance(x, str) and x.lstrip().startswith(('=', '+', '-', '@')) else x)
    return result.to_csv(index=False).encode('utf-8-sig')


def formatted(value, percent=False):
    if value is None or pd.isna(value):
        return 'N/A'
    return f'{value:.1f}%' if percent else f'{int(value):,}'


def display_frame(frame):
    """Use the same explicitly formatted table for the UI and workbook."""
    return frame.astype(object).where(pd.notna(frame), 'N/A')


def arrow_safe(frame):
    """Render columns mixing N/A and numbers without Arrow type coercion."""
    result = frame.copy()
    for column in result.columns:
        values = result[column].dropna()
        if any(isinstance(v, str) for v in values) and any(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
            result[column] = result[column].map(lambda value: f'{value:g}' if isinstance(value, (int, float)) and not isinstance(value, bool) else str(value))
    return result


def reset_loaded():
    st.session_state.pop('applied_scope', None)
    st.session_state.pop('discovery_result', None)
    st.session_state.pop('detail_results', None)
    st.session_state.pop('detail_errors', None)
    st.session_state.pop('selection_pending', None)
    st.session_state.pop('run_grid_signature', None)
    st.session_state['filter_cycle_keys'] = []


profiles = profile_config()
service = snapshot_service(config.CACHE_TTL_SECONDS, config.MOCK_MODE)
st.title('QA Execution Dashboard')
st.caption('Select test runs to define the reporting scope · QMetry current execution snapshot')
if config.MOCK_MODE:
    st.warning('Mock mode: example data is not Jira/QMetry data.')
try:
    presets = load_presets(PRESET_FILE)
except PresetError as exc:
    presets = {}
    st.sidebar.error(f'Saved filters unavailable: {exc}')

with st.sidebar:
    st.header('Data and filters')
    st.caption('Mode: ' + ('MOCK DATA' if config.MOCK_MODE else 'LIVE JIRA / QMETRY'))
    saved = st.selectbox('Saved filter', ['Choose a saved filter'] + sorted(presets, key=str.casefold), key='preset_select')
    if st.button('Load saved filter', disabled=saved not in presets, width='stretch'):
        reset_loaded()
        for name, value in presets[saved].items():
            st.session_state['filter_' + name] = value
        st.session_state['pending_preset_keys'] = list(presets[saved].get('cycle_keys', []))
        st.session_state['last_profile'] = (presets[saved].get('group'), presets[saved].get('track'))
        st.rerun()
    st.divider()
    st.subheader('1. Choose track')
    group = st.selectbox('Track group', list(profiles), key='filter_group')
    tracks = list(profiles[group])
    if st.session_state.get('filter_track') not in tracks:
        st.session_state['filter_track'] = tracks[0]
    track = st.selectbox('Track', tracks, key='filter_track')
    profile = profiles[group][track]
    if st.session_state.get('last_profile') != (group, track):
        reset_loaded()
        st.session_state['last_profile'] = (group, track)
        default_components = profile.get('components', [])
        if config.MOCK_MODE:
            default_components = [MOCK_COMPONENTS.get(track, 'Demo CBrv2')]
        st.session_state['filter_components'] = list(default_components)
        category_defaults = profile.get('categories', {})
        st.session_state['filter_sanity_labels'] = ['Demo Sanity'] if config.MOCK_MODE else list(category_defaults.get('Sanity', []))
        st.session_state['filter_regression_labels'] = ['Demo Regression'] if config.MOCK_MODE else list(category_defaults.get('Regression', []))
        st.session_state['filter_case_labels'] = []
    project_id = int(getattr(config, 'QMETRY_PROJECT_ID', 26100))
    st.caption(f'QMetry project ID: {project_id}')
    st.session_state.setdefault('filter_only_in_progress', True)
    only_in_progress = st.checkbox('Only in-progress runs', key='filter_only_in_progress')
    if st.button('Load available components', width='stretch'):
        try:
            with st.spinner('Loading project components...'):
                if config.MOCK_MODE:
                    st.session_state['component_options'] = list(MOCK_COMPONENTS.values()) + ['Demo CBrv2']
                else:
                    st.session_state['component_options'] = list_project_components(config.QMETRY_SETTINGS, project_id)
        except Exception as exc:
            st.warning(f'Component list unavailable: {exc}. Type component names manually.')
    components = st.multiselect('Run components', available(st.session_state.get('component_options', []), st.session_state.get('filter_components', [])),
        key='filter_components', accept_new_options=True, placeholder='Type a component and press Enter')
    st.caption('Profile values are starting examples. Confirm component and case labels with the track team.')
    st.subheader('Test-case categories')
    if st.button('Load available project labels', width='stretch'):
        try:
            with st.spinner('Loading project labels...'):
                st.session_state['project_label_options'] = service.project_labels(
                    config.QMETRY_SETTINGS, project_id, mock=config.MOCK_MODE).value
                st.session_state['project_label_project_id'] = project_id
        except Exception as exc:
            st.warning(f'Project labels unavailable: {exc}. You can type labels manually.')
    # Profile labels are available immediately. Previously fetched case labels
    # add suggestions on subsequent reruns, without making any API calls.
    category_defaults = profile.get('categories', {})
    suggested_labels = list(category_defaults.get('Sanity', [])) + list(category_defaults.get('Regression', []))
    if st.session_state.get('project_label_project_id') == project_id:
        suggested_labels.extend(st.session_state.get('project_label_options', []))
    for key in st.session_state.get('filter_cycle_keys', []):
        item = st.session_state.get('detail_results', {}).get(key)
        if item is not None:
            suggested_labels.extend(case_label_options(item.value[2]))
    if group == 'CBrv2':
        # The team's standard mapping applies across all CBrv2 tracks, even
        # to older saved filters and local profiles that contain only a subset.
        # Include the fixed labels in the widgets so the displayed selections
        # match the rules used by the report. Extra labels remain editable.
        for category, state_key in [('Sanity', 'filter_sanity_labels'),
                                    ('Regression', 'filter_regression_labels')]:
            required = report_config.CBRV2_SHARED_PROFILE['categories'][category]
            st.session_state[state_key] = merge_labels(required, st.session_state.get(state_key, []))
        st.caption('All standard CBrv2 labels are always included across tracks. You can add other labels.')
    sanity = st.multiselect('Sanity test-case labels', available(suggested_labels, st.session_state.get('filter_sanity_labels', [])), key='filter_sanity_labels', accept_new_options=True)
    regression = st.multiselect('Regression test-case labels', available(suggested_labels, st.session_state.get('filter_regression_labels', [])), key='filter_regression_labels', accept_new_options=True)
    st.caption('Labels on test cases classify the category. Project suggestions can also include labels from other assets.')
    if st.button('Fetch test runs', type='primary', width='stretch'):
        if not components:
            st.error('Select or type at least one component first.')
        else:
            try:
                rules = make_rules(group, track, components, profiles)
                scope = (group, track, tuple(components), project_id, only_in_progress)
                settings = dict(config.QMETRY_SETTINGS)
                settings['include_all_cycle_statuses'] = not only_in_progress
                with st.spinner('Searching test runs (test cases are not fetched yet)...'):
                    found = service.discover(settings, project_id, rules, config.IN_PROGRESS_STATUSES)
                st.session_state['applied_scope'] = scope
                st.session_state['discovery_result'] = found
                st.session_state['detail_results'] = {}
                st.session_state['detail_errors'] = {}
                st.session_state.pop('run_grid_signature', None)
                all_keys = [cycle['key'] for cycle in found.value]
                pending = st.session_state.pop('pending_preset_keys', None)
                if pending is None:
                    st.session_state['filter_cycle_keys'] = all_keys
                else:
                    missing = [key for key in pending if key not in set(all_keys)]
                    st.session_state['filter_cycle_keys'] = [key for key in pending if key in set(all_keys)]
                    if missing:
                        st.warning('Some saved runs are not present in this discovery; they were not selected: ' + ', '.join(missing))
            except Exception as exc:
                reset_loaded()
                st.error(f'Unable to fetch test runs: {exc}')
    if st.button('Force refresh / clear cache', width='stretch'):
        service.clear()
        reset_loaded()
        st.info('Cache cleared. Fetch test runs again for a fresh snapshot.')
    if st.button('Test Jira connection', width='stretch'):
        try:
            JiraClient(config.JIRA_BASE_URL, config.JIRA_API_TOKEN, username=config.JIRA_USERNAME,
                       timeout=config.HTTP_TIMEOUT, page_size=config.JIRA_PAGE_SIZE, verify=config.VERIFY_TLS).check_connection()
            st.success('Jira connection successful. QMetry has not been tested by this button.')
        except Exception as exc:
            st.error(f'Jira connection failed: {exc}')

scope = st.session_state.get('applied_scope')
discovered = st.session_state.get('discovery_result')
if not scope or discovered is None:
    st.markdown(f'**Reporting Scope: {track} | 0 Selected Test Runs**')
    st.caption('Selected run IDs: None')
    st.info('Choose a track and component, then select Fetch test runs. The first request lists runs without fetching every test case.')
    st.stop()
if (group, track, tuple(components), project_id, only_in_progress) != scope:
    st.markdown(f'**Reporting Scope: {track} | 0 Selected Test Runs**')
    st.caption('Selected run IDs: None')
    st.warning('Your track, component or run-status selection changed. Fetch test runs again to use the new selection.')
    st.stop()
raw_cycles = discovered.value
all_keys = [cycle['key'] for cycle in raw_cycles]
run_lookup = {cycle['key']: cycle for cycle in raw_cycles}
if len(run_lookup) != len(raw_cycles):
    st.error('Duplicate test-run keys in discovery; reporting is unavailable.')
    st.stop()
st.caption(f'Run list retrieved: {discovered.fetched_at} · {len(raw_cycles):,} runs · ' + ('cached' if discovered.from_cache else 'fresh API/mock response'))
skipped_runs = getattr(raw_cycles, 'skipped', [])
if skipped_runs:
    st.caption(f'{len(skipped_runs):,} run(s) excluded because their QMetry status was unavailable. Counts use the remaining selected runs.')
    with st.expander('View excluded test runs'):
        for run in skipped_runs:
            st.write(f"{run['key']}: {run['reason']}")
if not raw_cycles:
    st.markdown(f'**Reporting Scope: {track} | 0 Selected Test Runs**')
    st.caption('Selected run IDs: None')
    st.info('No runs with an available matching status were found for this track and component selection.')
    st.stop()

st.subheader('2. Select test runs')
search = st.text_input('Search run key or summary', key='run_search')
run_labels = text_options(label for cycle in raw_cycles for label in cycle.get('labels', []))
run_components = text_options(component for cycle in raw_cycles for component in cycle.get('components', []))
a, b, c = st.columns(3)
with a:
    label_filter = st.multiselect('Filter list by run labels', run_labels, key='run_list_labels')
with b:
    component_filter = st.multiselect('Filter list by components', run_components, key='run_list_components')
with c:
    status_filter = st.multiselect('Filter list by run status', text_options(cycle.get('status') for cycle in raw_cycles), key='run_list_status')

def any_match(source, picked):
    return not picked or bool({str(x).casefold() for x in source} & {str(x).casefold() for x in picked})

visible_runs = [cycle for cycle in raw_cycles
    if (not search or search.casefold() in str(cycle.get('key','')).casefold() or search.casefold() in str(cycle.get('summary','')).casefold())
    and any_match(cycle.get('labels', []), label_filter)
    and any_match(cycle.get('components', []), component_filter)
    and (not status_filter or cycle.get('status') in status_filter)]
visible_keys = [cycle['key'] for cycle in visible_runs]
all_column, visible_column, clear_column = st.columns(3)
bulk_selection = False
if all_column.button('Select all test runs', width='stretch',
                     help='Select every fetched run, including runs hidden by the current filters.'):
    st.session_state['filter_cycle_keys'] = list(all_keys)
    bulk_selection = True
if visible_column.button('Select all visible runs', width='stretch'):
    current_selection = set(st.session_state.get('filter_cycle_keys', [])) | set(visible_keys)
    st.session_state['filter_cycle_keys'] = [key for key in all_keys if key in current_selection]
    bulk_selection = True
if clear_column.button('Deselect all runs', width='stretch'):
    st.session_state['filter_cycle_keys'] = []
    bulk_selection = True
# Keep the editor's source stable between edits; regenerate its key and source
# after a filter or bulk-selection change. Hidden runs retain their selection.
signature = (tuple(all_keys), tuple(visible_keys))
if bulk_selection or st.session_state.get('run_grid_signature') != signature:
    st.session_state['run_grid_signature'] = signature
    st.session_state['run_grid_revision'] = st.session_state.get('run_grid_revision', 0) + 1
    st.session_state['run_grid_base'] = list(st.session_state.get('filter_cycle_keys', []))
base_selection = set(st.session_state.get('run_grid_base', []))
run_list = pd.DataFrame([{'Selected': c['key'] in base_selection, 'Test run': c['key'],
    'Summary': c.get('summary',''), 'Status': c.get('status',''),
    'Components': ', '.join(c.get('components', [])), 'Run labels': ', '.join(c.get('labels', [])),
    'Last updated': c.get('updated','')} for c in visible_runs],
    columns=['Selected','Test run','Summary','Status','Components','Run labels','Last updated'])
if visible_runs:
    edited_runs = st.data_editor(run_list, key=f"run_grid_{st.session_state['run_grid_revision']}",
        disabled=['Test run', 'Summary', 'Status', 'Components', 'Run labels', 'Last updated'],
        hide_index=True, width='stretch', alt='Select test runs for reporting')
    current_selection = set(st.session_state.get('filter_cycle_keys', [])) - set(visible_keys)
    current_selection.update(edited_runs.loc[edited_runs['Selected'].fillna(False), 'Test run'].tolist())
    st.session_state['filter_cycle_keys'] = [key for key in all_keys if key in current_selection]
selected_keys = list(st.session_state.get('filter_cycle_keys', []))
st.markdown(f'**Reporting Scope: {track} | {len(selected_keys)} Selected Test Runs**')
st.caption('Selected run IDs: ' + (', '.join(selected_keys) if selected_keys else 'None'))
st.caption('Search and filters change the visible list only; selected runs remain selected until removed.')

st.subheader('3. Fetch selected test-case details')
st.caption('Only the selected runs are requested. Previously fetched, unexpired run details can be reused.')
if st.button('Fetch selected test run details', type='primary', disabled=not selected_keys):
    loaded = st.session_state.setdefault('detail_results', {})
    failures = {}
    rules = make_rules(scope[0], scope[1], scope[2], profiles)
    settings = dict(config.QMETRY_SETTINGS)
    settings['include_all_cycle_statuses'] = not scope[4]
    progress = st.progress(0, text='Fetching selected runs...')
    for index, key in enumerate(selected_keys):
        try:
            item = service.normalized_run(settings, project_id, rules, config.IN_PROGRESS_STATUSES,
                run_lookup[key], status_aliases=config.STATUS_ALIASES,
                firmware_pattern=getattr(config,'FIRMWARE_PATTERN',''), release_pattern=getattr(config,'RELEASE_PATTERN',''),
                execution_type_source=getattr(config,'EXECUTION_TYPE_SOURCE','keywords_first'))
            cycle_frame, _, _, notes = item.value
            if len(cycle_frame) != 1 or cycle_frame.iloc[0]['key'] != key:
                raise ValueError('Run could not be classified safely; check its component, type and naming rules. ' + ' '.join(notes))
            loaded[key] = item
        except Exception as exc:
            loaded.pop(key, None)
            failures[key] = str(exc)
            if 'HTTP 429' in str(exc):
                # Do not continue flooding a server that has rate-limited us.
                break
        progress.progress((index+1)/len(selected_keys), text=f'Processed {index+1} of {len(selected_keys)} selected runs')
    st.session_state['detail_errors'] = failures
    progress.empty()
    if not failures:
        st.success('Selected run details are ready.')

loaded = st.session_state.setdefault('detail_results', {})
loaded = {key: result for key, result in loaded.items() if key in run_lookup}
st.session_state['detail_results'] = loaded
errors = st.session_state.get('detail_errors', {})
missing = [key for key in selected_keys if key not in loaded]
if not selected_keys:
    st.info('No test runs are selected. Select runs to see a report.')
    st.stop()
if missing:
    failed = [key for key in missing if key in errors]
    if failed:
        st.error('Some selected test runs could not be fetched. Retry after checking the details below.')
        for key in failed:
            st.error(f'{key}: {errors[key]}')
        if len(failed) < len(missing):
            st.caption('Other selected runs are still waiting for their details to be fetched.')
    else:
        st.caption('Select Fetch selected test run details to load the cases for your reporting scope.')
    st.stop()

cycle_frames, current_frames, classification_warnings, timestamps = [], [], [], []
for key in selected_keys:
    result = loaded[key]
    cycle_frame, _, current_frame, warnings = result.value
    cycle_frames.append(cycle_frame)
    current_frames.append(current_frame)
    classification_warnings.extend(warnings)
    timestamps.append(result.fetched_at)
cycles = pd.concat(cycle_frames, ignore_index=True) if cycle_frames else pd.DataFrame(columns=CYCLE_COLUMNS)
current = pd.concat(current_frames, ignore_index=True) if current_frames else pd.DataFrame(columns=CURRENT_COLUMNS)
# Pass only fetched frames; selection helper checks selection and completeness.
try:
    report_scope = apply_reporting_scope(cycles, current, selected_keys, loaded_keys=selected_keys)
except ReportingScopeError as exc:
    st.error(f'Reporting scope unavailable: {exc}')
    st.stop()
source_time = min(timestamps)
st.caption(f'Case details ready for {len(selected_keys)} selected runs · oldest snapshot: {source_time} UTC')
try:
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(source_time)).total_seconds()
    if age > config.CACHE_TTL_SECONDS:
        st.warning('Some displayed details are older than the cache TTL. Fetch selected details again for a fresh snapshot.')
except (TypeError, ValueError):
    st.warning('Could not determine the snapshot age; verify the refresh timestamp before reporting.')

with st.sidebar:
    st.divider()
    st.subheader('Save current selection')
    save_name = st.text_input('Filter name', placeholder='e.g. XLE weekly report')
    overwrite = st.checkbox('Replace filter with the same name')
    if st.button('Save filter', width='stretch'):
        try:
            save_preset(PRESET_FILE, save_name, {'group':group, 'track':track, 'project_id':project_id,
                'components':list(components), 'cycle_keys':list(selected_keys),
                'sanity_labels':list(sanity), 'regression_labels':list(regression),
                'case_labels':[], 'cycle_labels':[], 'execution_type':'Both',
                'only_in_progress':only_in_progress}, overwrite=overwrite)
            st.success('Filter saved on this computer.')
        except PresetError as exc:
            st.error(str(exc))

try:
    category_rules = dict(profile.get('categories', {}))
    category_rules.update({'Sanity': sanity, 'Regression': regression})
    area_rules = profile.get('functional_areas', {})
    priority_rules = profile.get('priorities', {})
    if group == 'CBrv2':
        baseline = report_config.CBRV2_SHARED_PROFILE
        category_rules = merge_label_rules(baseline['categories'], category_rules)
        area_rules = merge_label_rules(baseline['functional_areas'], area_rules)
        priority_rules = merge_label_rules(baseline['priorities'], priority_rules)
    report = calculate_scope_report(report_scope, category_rules,
        include_wip=bool(config.WIP_COUNTS_AS_EXECUTED),
        automation_field=getattr(config, 'AUTOMATION_STATUS_FIELD', report_config.AUTOMATION_STATUS_FIELD),
        automated_value=getattr(config, 'AUTOMATION_DONE_VALUE', report_config.AUTOMATION_DONE_VALUE),
        non_automated_values=getattr(config, 'AUTOMATION_OTHER_VALUES', ()),
        other_is_non_automated=getattr(config, 'AUTOMATION_OTHER_IS_NON_AUTOMATED', True),
        functional_area_rules=area_rules,
        priority_rules=priority_rules,
        conflict_policy=getattr(config, 'CATEGORY_CONFLICT_POLICY', report_config.CATEGORY_CONFLICT_POLICY))
except Exception as exc:
    st.error(f'Report could not be safely calculated: {exc}')
    st.stop()
routine_notices = {
    'Some selected assignments have unavailable case labels; category counts are unavailable.',
    'Some assignments do not match configured category labels; see Unmapped case details.',
    'Automation metrics unavailable until an authoritative per-case status field and values are verified.',
}
visible_warnings = list(classification_warnings) + [item for item in report.warnings if item not in routine_notices]
for warning in visible_warnings:
    st.warning(warning)

st.subheader('Execution overview')
for labels in [('Total Planned','Executed','Passed','Failed','Blocked'),
               ('Not Executed','Automation Planned','Automation Executed','Automation %','Execution %')]:
    cols=st.columns(len(labels))
    for col, label in zip(cols,labels):
        col.metric(label, formatted(report.overview[label], '%' in label), border=True)
st.caption('Counts are cycle-specific assignments. Not Applicable and Deferred are excluded; WIP is excluded from Executed by default.')
st.caption(f'{len(report.excluded):,} Not Applicable / Deferred assignments excluded from the selected runs.')
if report.overview['Automation Planned'] is None:
    field = report.automation_field
    statuses = (report.assignments[field] if field and field in report.assignments.columns
                else pd.Series(None, index=report.assignments.index, dtype=object))
    allowed_statuses = {str(report.automated_value).strip().casefold()}
    allowed_statuses.update(str(value).strip().casefold() for value in report.non_automated_values)
    def unavailable_status(value):
        if not isinstance(value, str) or not value.strip():
            return True
        return not report.other_is_non_automated and value.strip().casefold() not in allowed_statuses
    unknown = statuses.map(unavailable_status)
    with st.expander('Review test cases with unavailable automation status'):
        st.caption('These selected-run cases have no usable test-case status. Automation totals remain N/A rather than guessing.')
        diagnostics = report.assignments.loc[unknown].reindex(columns=['cycle_key', 'case_key', 'status', 'report_category']).copy()
        diagnostics['test_case_status'] = statuses.loc[unknown]
        st.dataframe(readable(diagnostics), hide_index=True, width='stretch',
                     alt='Selected test cases with unavailable automation status')
        st.download_button('Download unavailable statuses CSV', csv_safe(diagnostics),
                           file_name='unavailable_test_case_statuses.csv', mime='text/csv')
if st.toggle('Show execution charts', value=False):
    chart_columns = st.columns(2)
    with chart_columns[0]:
        st.caption('Current execution result for selected runs')
        counts = report.assignments['status'].value_counts().reindex(
            ['Passed', 'Failed', 'Blocked', 'Work in Progress', 'Not Executed'], fill_value=0)
        st.bar_chart(counts, color='#3168c9')
    with chart_columns[1]:
        st.caption('Selected-run planned and executed assignments')
        comparison = report.run_details.set_index('key')[['total_planned','total_executed']].rename(
            columns={'total_planned':'Planned','total_executed':'Executed'})
        st.bar_chart(comparison, color=['#9aaec7', '#3168c9'])
coverage_details = display_frame(report.coverage)
# The reference report leaves categories without configured labels blank.
# An unavailable value in a configured category remains visibly N/A.
configured_categories = {name: bool(labels) for name, labels in category_rules.items()}
for category in coverage_details['Category']:
    if not configured_categories.get(category, False):
        mask = coverage_details['Category'].eq(category)
        for column in coverage_details.columns:
            if column != 'Category':
                coverage_details.loc[mask, column] = ''
coverage_display = coverage_details[['Category', 'Status', 'Total Planned', 'Passed', 'Failed', 'Automation %']].rename(
    columns={'Total Planned':'Total', 'Automation %':'Auto%'})
st.subheader('Test coverage summary')
st.caption(f'Auto% = (automated Passed + automated Failed) / total planned × 100. A case is automated when its own status is {report.automated_value}. N/A means unavailable or no denominator.')
coverage_event = st.dataframe(arrow_safe(coverage_display), hide_index=True, width='stretch',
    on_select='rerun', selection_mode='single-row', key='coverage_table')
st.download_button('Download coverage summary CSV', csv_safe(coverage_display), file_name='coverage_summary.csv', mime='text/csv')
st.subheader('Automated executions by category')
st.caption('Each category uses its own planned total. Unmapped and ambiguous assignments are shown separately when present.')
automation_columns = ['Category', 'Total Planned', 'Automation Passed', 'Automation Failed', 'Automation %']
automation_categories = {'Sanity', 'Regression'} | {
    name for name, configured in configured_categories.items() if configured
}
automation_breakdown = report.coverage.loc[report.coverage['Category'].isin(automation_categories), automation_columns].copy()
remaining = grouped_breakdown(report, ['report_category'])
if not remaining.empty:
    remaining = remaining.loc[remaining['report_category'].isin(['Unmapped', 'Ambiguous', 'Labels unavailable']),
                              ['report_category', 'Total Planned', 'Automation Passed', 'Automation Failed', 'Automation %']]
    if not remaining.empty:
        extra = remaining.rename(columns={'report_category':'Category'})
        automation_breakdown = pd.DataFrame(
            automation_breakdown.to_dict('records') + extra.to_dict('records'), columns=automation_columns)
st.dataframe(arrow_safe(display_frame(automation_breakdown)), hide_index=True, width='stretch',
             alt='Automated executions and planned totals by category')
with st.expander('Detailed execution metrics'):
    st.dataframe(arrow_safe(coverage_details), hide_index=True, width='stretch')
    st.download_button('Download detailed coverage CSV', csv_safe(coverage_details), file_name='coverage_metrics.csv', mime='text/csv')
st.subheader('Selected test-run details')
details = report.run_details.copy()
details['detail_fetched_at_utc'] = details['key'].map(lambda key: loaded[key].fetched_at)
st.dataframe(readable(details), hide_index=True, width='stretch')
st.download_button('Download selected runs CSV', csv_safe(details), file_name='selected_test_runs.csv', mime='text/csv')
if st.toggle('Show test-case drilldown', value=False):
    breakdown = grouped_breakdown(report, ['report_category', 'functional_area', 'priority', 'cycle_key'])
    st.caption('Breakdown by category, configured functional area, priority and run. Unmapped and ambiguous cases are visible.')
    st.dataframe(arrow_safe(display_frame(readable(breakdown))), hide_index=True, width='stretch')
    categories = text_options(report.assignments['report_category'])
    chosen = coverage_event.selection.rows
    chosen_category = coverage_display.iloc[chosen[0]]['Category'] if chosen and chosen[0] < len(coverage_display) else 'All'
    category_options = ['All'] + categories
    preferred_index = category_options.index(chosen_category) if chosen_category in category_options else 0
    view_category = st.selectbox('Reporting category', category_options, index=preferred_index,
        help='Select a category in the coverage table or choose it here to inspect cases.')
    case_view = report.assignments if view_category == 'All' else report.assignments[report.assignments['report_category'] == view_category]
    result_options = ['All'] + text_options(case_view['status'])
    chosen_result = st.selectbox('Execution result', result_options,
        help='Choose Passed, Failed, Blocked or another result to inspect the cases behind that count.')
    if chosen_result != 'All':
        case_view = case_view[case_view['status'] == chosen_result]
    automated_label = f'Automated ({report.automated_value})'
    auto_choice = st.selectbox('Test-case automation status',
        ['All', automated_label, 'Other status', 'Status unavailable'],
        help='Automation is based on the test case status, separate from its execution result and category labels.')
    if auto_choice != 'All':
        field = report.automation_field
        values = (case_view[field] if field and field in case_view.columns else pd.Series(None, index=case_view.index, dtype=object))
        normalized = values.map(lambda value: value.strip().casefold() if isinstance(value, str) and value.strip() else None)
        done = str(report.automated_value).strip().casefold()
        if auto_choice == automated_label:
            case_view = case_view[normalized.eq(done)]
        elif auto_choice == 'Other status':
            case_view = case_view[normalized.notna() & normalized.ne(done)]
        else:
            case_view = case_view[normalized.isna()]
    st.dataframe(readable(case_view), hide_index=True, width='stretch')
    st.download_button('Download selected test cases CSV', csv_safe(case_view), file_name='selected_test_cases.csv', mime='text/csv')
if st.toggle('Show excluded assignments', value=False):
    st.caption('Not Applicable and Deferred assignments are excluded after choosing each current result.')
    st.dataframe(readable(report.excluded), hide_index=True, width='stretch')

st.subheader('Darius reporting')
st.caption('The workbook uses the same selected-run overview and coverage shown above. A new report is generated; the original template is not available.')
overview_display = {key: (formatted(value, True) if '%' in key else (value if value is not None and not pd.isna(value) else 'N/A')) for key,value in report.overview.items()}
snapshot_hash = hashlib.sha256(pd.util.hash_pandas_object(report.assignments.astype(str), index=True).values.tobytes()
    + pd.util.hash_pandas_object(report.excluded.astype(str), index=True).values.tobytes()
    + pd.util.hash_pandas_object(details.astype(str), index=True).values.tobytes()).hexdigest()
report_signature = hashlib.sha256(json.dumps({'group':group, 'track':track, 'keys':list(selected_keys),
    'timestamps':timestamps, 'category_rules':category_rules, 'sanity':list(sanity), 'regression':list(regression),
    'overview':overview_display, 'coverage':coverage_display.to_json(), 'details':coverage_details.to_json(),
    'snapshot':snapshot_hash, 'warnings':visible_warnings,
    'policy':getattr(config, 'CATEGORY_CONFLICT_POLICY', report_config.CATEGORY_CONFLICT_POLICY)}, sort_keys=True).encode()).hexdigest()
if st.button('Prepare Darius Excel report'):
    try:
        workbook = build_darius_workbook(group=group, track=track, selected_run_ids=list(selected_keys),
            source_refreshed_at=source_time, coverage=coverage_display, coverage_details=coverage_details, run_details=details,
            case_details=report.assignments, excluded_details=report.excluded,
            overview=overview_display, warnings=visible_warnings, details_complete=True)
        st.session_state['prepared_excel'] = (report_signature, workbook)
    except ReportError as exc:
        st.session_state.pop('prepared_excel', None)
        st.error(f'Excel report unavailable: {exc}')
prepared = st.session_state.get('prepared_excel')
if prepared and prepared[0] == report_signature:
    st.download_button('Download Darius Excel report', prepared[1], file_name='darius_qa_report.xlsx',
        mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
