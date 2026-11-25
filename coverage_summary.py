"""Category coverage from current planned cycle assignments.

All counts are cycle-specific planned assignments, not unique test cases or
execution attempts. Input must already contain the latest result per assignment.
"""
from __future__ import annotations

import pandas as pd
from data_processor import DataValidationError, _case_labels, reportable_assignments
from metrics import calculate_metrics

CATEGORIES = ('Sanity', 'Functional', 'Regression', 'Interop', 'Security', 'Performance')
SUMMARY_COLUMNS = ['Category', 'Status', 'Total', 'Passed', 'Auto%', 'Notes']


def build_coverage_summary(cycles, current, category_rules, *,
                           label_scope='case', auto_percent_mode='executed_over_planned',
                           include_wip=False):
    """Return (summary, warnings) for exact, case-insensitive test-case labels.

    category_rules maps category names to any matching test-case label. An empty
    selection means not configured (blank metrics), distinct from zero matches.
    If even one test-case label is unavailable, matching counts are unavailable
    for all configured categories: silently excluding that assignment would
    undercount. The caller should display the accompanying warnings.

    Auto% = executed automation assignments / all category planned assignments.
    Executed means passed, failed, blocked, and optionally WIP. A zero planned
    denominator is shown blank. Workflow Status comes from matching cycles,
    never inferred from test execution status. Category overlap is permitted but
    warned: categories must not be summed to obtain an overall total.
    """
    if label_scope != 'case':
        raise DataValidationError('Coverage categories require test-case labels.')
    if auto_percent_mode not in ('executed_over_planned', 'unavailable'):
        raise DataValidationError('Unknown coverage Auto% formula.')
    if not isinstance(category_rules, dict):
        raise DataValidationError('Category labels must be supplied as a dictionary.')
    unknown_categories = set(category_rules) - set(CATEGORIES)
    if unknown_categories:
        raise DataValidationError('Unknown coverage categories: ' + ', '.join(sorted(unknown_categories)))
    if not isinstance(cycles, pd.DataFrame) or not isinstance(current, pd.DataFrame):
        raise DataValidationError('Coverage requires cycle and assignment data frames.')

    required_cycles = {'key', 'status'}
    required_current = {'cycle_key', 'instance_id', 'status', 'execution_type'}
    if required_cycles - set(cycles.columns) or required_current - set(current.columns):
        raise DataValidationError('Coverage data is missing required cycle or assignment fields.')
    if cycles['key'].isna().any() or cycles['key'].duplicated().any() or cycles['key'].astype(str).str.strip().eq('').any():
        raise DataValidationError('Coverage requires distinct, non-empty cycle keys.')
    if current[['cycle_key', 'instance_id']].isna().any().any() or current[['cycle_key', 'instance_id']].astype(str).apply(lambda c: c.str.strip().eq('')).any().any():
        raise DataValidationError('Coverage requires a cycle and assignment identifier for every row.')
    if current.duplicated(['cycle_key', 'instance_id']).any():
        raise DataValidationError('Coverage requires one current result per planned assignment.')
    if not set(current['cycle_key']).issubset(set(cycles['key'])):
        raise DataValidationError('Coverage assignments contain unknown cycle keys.')

    # Exclusion is based on the current assignment result, after the caller's
    # attempt reduction. Excluded cases cannot affect labels or denominators.
    current = reportable_assignments(current)

    warnings = []
    normalized_rules = {}
    for category in CATEGORIES:
        labels = category_rules.get(category, [])
        if not isinstance(labels, (list, tuple, set)) or any(not isinstance(x, str) or not x.strip() for x in labels):
            raise DataValidationError(f'{category}: labels must be a list of non-empty strings.')
        normalized_rules[category] = {x.strip().casefold() for x in labels}
    configured = any(normalized_rules.values())
    known_labels = ('case_labels' in current.columns and
                    all(_case_labels(x) is not None for x in current['case_labels']))
    if configured and not known_labels and not current.empty:
        warnings.append('Some test-case labels are unavailable. Category counts are unavailable until all selected assignments have labels.')
    label_sets = current['case_labels'].map(lambda x: {label.casefold() for label in _case_labels(x)}) if known_labels else None
    cycle_status = cycles.set_index('key')['status']
    matched_masks = []
    rows = []
    for category in CATEGORIES:
        labels = normalized_rules[category]
        row = {'Category': category, 'Status': None, 'Total': None,
               'Passed': None, 'Auto%': None, 'Notes': ''}
        if not labels or (not known_labels and not current.empty):
            rows.append(row)
            continue
        matched = label_sets.map(lambda values: bool(values & labels)) if label_sets is not None else pd.Series(False, index=current.index)
        selected = current.loc[matched]
        matched_masks.append(matched.astype(int))
        stats = calculate_metrics(selected, include_wip)
        row['Total'] = stats['total_planned']
        row['Passed'] = stats['total_passed']
        if not selected.empty:
            statuses = [cycle_status.loc[key] for key in selected['cycle_key'].drop_duplicates()]
            if any(not isinstance(s, str) or not s.strip() for s in statuses):
                warnings.append(f'{category}: cycle status is unavailable for at least one matching run.')
            else:
                names = {s.strip().casefold(): s.strip() for s in statuses}
                row['Status'] = next(iter(names.values())) if len(names) == 1 else 'Mixed'
            types = selected['execution_type']
            if not types.isin(['Manual', 'Automation']).all():
                warnings.append(f'{category}: automation type is unavailable for at least one assignment; Auto% is unavailable.')
            elif auto_percent_mode == 'executed_over_planned':
                auto = calculate_metrics(selected[types.eq('Automation')], include_wip)
                row['Auto%'] = 100.0 * auto['total_executed'] / stats['total_planned']
        rows.append(row)
    if len(matched_masks) > 1 and (pd.concat(matched_masks, axis=1).sum(axis=1) > 1).any():
        warnings.append('Some assignments match more than one category; do not sum category totals.')
    return pd.DataFrame(rows, columns=SUMMARY_COLUMNS), warnings

