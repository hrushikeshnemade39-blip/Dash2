"""Calculate coverage only from a validated explicit ReportingScope.

Automation metrics require an explicitly configured, authoritative per-case
status field. Run names, run type and execution status are never substituted.
"""
from __future__ import annotations

from dataclasses import dataclass
import pandas as pd

from data_processor import DataValidationError, _case_labels, reportable_assignments, EXCLUDED_STATUSES
from metrics import calculate_metrics, cycle_summary
from reporting_scope import ReportingScope

CATEGORIES = ('Sanity', 'Functional', 'Regression', 'Interop', 'Security', 'Performance')
COVERAGE_COLUMNS = ['Category', 'Status', 'Total Planned', 'Executed', 'Passed',
                    'Failed', 'Blocked', 'Not Executed', 'Automation Planned',
                    'Automation Executed', 'Automation Passed', 'Automation Failed',
                    'Automation %', 'Automation Planning Coverage %',
                    'Execution %']


@dataclass(frozen=True)
class ScopeReport:
    scope: ReportingScope
    overview: dict | None
    coverage: pd.DataFrame
    run_details: pd.DataFrame
    assignments: pd.DataFrame
    excluded: pd.DataFrame
    warnings: tuple[str, ...]
    include_wip: bool = False
    automation_field: str | None = None
    automated_value: str = 'Done'
    non_automated_values: tuple[str, ...] = ()
    other_is_non_automated: bool = False


def _percentage(numerator, denominator):
    return 100.0 * numerator / denominator if denominator else None


def _labels_by_category(category_rules):
    if not isinstance(category_rules, dict):
        raise DataValidationError('Category rules must be a mapping of category to case labels.')
    if set(category_rules) - set(CATEGORIES):
        raise DataValidationError('Unknown case-label category in reporting rules.')
    parsed = {}
    for category in CATEGORIES:
        values = category_rules.get(category, [])
        if not isinstance(values, (list, tuple, set)) or any(not isinstance(v, str) or not v.strip() for v in values):
            raise DataValidationError(f'{category} labels must be a list of nonempty strings.')
        parsed[category] = {value.strip().casefold() for value in values}
    return parsed


def _dimension_rules(rules, name, allowed=None):
    if rules is None:
        return {}
    if not isinstance(rules, dict):
        raise DataValidationError(f'{name} rules must map names to label lists.')
    if allowed is not None and set(rules) - set(allowed):
        raise DataValidationError(f'Unsupported {name} name in label rules.')
    parsed = {}
    for key, values in rules.items():
        if not isinstance(key, str) or not key.strip():
            raise DataValidationError(f'{name} names must be nonempty strings.')
        if not isinstance(values, (list, tuple, set)) or any(not isinstance(v, str) or not v.strip() for v in values):
            raise DataValidationError(f'{name} labels must be lists of nonempty strings.')
        parsed[key] = {value.strip().casefold() for value in values}
    return parsed


def _dimension_matches(raw, rules):
    parsed = _case_labels(raw)
    if parsed is None:
        return None
    labels = {value.casefold() for value in parsed}
    return [name for name, selected in rules.items() if labels & selected]


def _classify_label_dimension(raw, rules, preferred=None):
    matches = _dimension_matches(raw, rules)
    if matches is None:
        return 'Labels unavailable'
    if len(matches) > 1 and preferred in matches:
        return preferred
    return matches[0] if len(matches) == 1 else ('Ambiguous' if matches else 'Unmapped')


def _automatic(frame, field, automated_value, other_values, include_wip, other_is_non_automated=False):
    """Count confirmed automated cases and calculate Passed + Failed coverage.

    Automation Executed retains the normal execution definition (which can
    include Blocked or WIP). The Auto% numerator is explicitly only Passed and
    Failed automated cases; its denominator is every reportable planned case.
    """
    unavailable={'Automation Planned': None, 'Automation Executed': None,
                 'Automation Passed': None, 'Automation Failed': None,
                 'Automation %': None, 'Automation Planning Coverage %': None}
    if field is None or not isinstance(field, str) or not field.strip() or field not in frame.columns:
        return unavailable
    if not isinstance(automated_value, str) or not automated_value.strip():
        raise DataValidationError('A confirmed automated status value is required.')
    if not isinstance(other_values,(list,tuple,set)) or any(not isinstance(x,str) or not x.strip() for x in other_values):
        raise DataValidationError('Confirmed non-automated statuses must be a list of strings.')
    yes=automated_value.strip().casefold()
    no={s.strip().casefold() for s in other_values}
    if yes in no:
        raise DataValidationError('Automated status is also listed as non-automated.')
    values=[]
    for raw in frame[field]:
        if not isinstance(raw,str) or not raw.strip():
            return unavailable
        normalized=raw.strip().casefold()
        if normalized != yes and normalized not in no and not other_is_non_automated:
            return unavailable
        values.append(normalized == yes)
    mask=pd.Series(values,index=frame.index,dtype=bool)
    automated=frame.loc[mask]
    counts=calculate_metrics(automated,include_wip)
    planned, executed=counts['total_planned'],counts['total_executed']
    passed, failed=counts['total_passed'],counts['total_failed']
    return {'Automation Planned':planned,'Automation Executed':executed,
            'Automation Passed':passed, 'Automation Failed':failed,
            'Automation %':_percentage(passed + failed,len(frame)),
            'Automation Planning Coverage %':_percentage(planned,len(frame))}


def _row_metrics(frame, auto_field, auto_value, non_auto_values, include_wip, other_is_non_automated=False):
    counts=calculate_metrics(frame,include_wip)
    values={'Total Planned':counts['total_planned'], 'Executed':counts['total_executed'],
            'Passed':counts['total_passed'], 'Failed':counts['total_failed'],
            'Blocked':counts['total_blocked'], 'Not Executed':counts['not_executed'],
            'Execution %':_percentage(counts['total_executed'],counts['total_planned'])}
    values.update(_automatic(frame,auto_field,auto_value,non_auto_values,include_wip,other_is_non_automated))
    return values


def calculate_scope_report(scope, category_rules, *, include_wip=False,
                           automation_field=None, automated_value='Done',
                           non_automated_values=(), functional_area_rules=None,
                           priority_rules=None, conflict_policy='review',
                           other_is_non_automated=False):
    """Return report and audit frames from selected-and-loaded runs only.

    Matching labels uses case-insensitive exact OR within a category. A case
    matching multiple categories is flagged Ambiguous and counted in none;
    one matching none is Unmapped. Missing labels block category metrics rather
    than silently excluding potentially relevant cases. Excluded results are
    kept in a separate selected-scope audit frame. Percentages are None for a
    zero denominator. With no selection no overview or report is produced.
    """
    if not isinstance(scope,ReportingScope):
        raise DataValidationError('A validated reporting scope is required.')
    if not isinstance(other_is_non_automated, bool):
        raise DataValidationError('other_is_non_automated must be true or false.')
    if conflict_policy not in ('review', 'sanity_first', 'regression_first'):
        raise DataValidationError('Unknown category conflict policy.')
    rules=_labels_by_category(category_rules)
    area_rules=_dimension_rules(functional_area_rules, 'functional area')
    priorities=_dimension_rules(priority_rules, 'priority', allowed=('P0', 'P1', 'P2', 'P3'))
    if scope.is_empty:
        return ScopeReport(scope,None,pd.DataFrame(columns=COVERAGE_COLUMNS),
                           pd.DataFrame(),scope.assignments.copy(),scope.assignments.copy(),(),
                           include_wip, automation_field, automated_value, tuple(non_automated_values),
                           other_is_non_automated)
    current=scope.assignments.copy()
    eligible=reportable_assignments(current)
    excluded=current.loc[current['status'].isin(EXCLUDED_STATUSES)].copy()
    if 'case_labels' not in eligible:
        eligible['case_labels'] = None
    preferred = {'review': None, 'sanity_first': 'Sanity', 'regression_first': 'Regression'}[conflict_policy]
    candidates=[_dimension_matches(raw, rules) for raw in eligible['case_labels']]
    categories=[_classify_label_dimension(raw, rules, preferred) for raw in eligible['case_labels']]
    eligible['report_category']=categories
    eligible['category_matches']=[tuple(x) if x is not None else None for x in candidates]
    eligible['functional_area']=[_classify_label_dimension(raw, area_rules) for raw in eligible['case_labels']]
    eligible['priority']=[_classify_label_dimension(raw, priorities) for raw in eligible['case_labels']]
    warnings=[]
    if any(x=='Labels unavailable' for x in categories) and any(rules.values()):
        warnings.append('Some selected assignments have unavailable case labels; category counts are unavailable.')
    if any(x=='Ambiguous' for x in categories):
        warnings.append('Some assignments match multiple categories and are flagged Ambiguous; they are not counted twice.')
    if any(x is not None and len(x)>1 and category != 'Ambiguous'
           for x, category in zip(candidates, categories)):
        warnings.append(f'Some assignments match multiple categories; the configured {conflict_policy} rule selected one category.')
    if any(x=='Unmapped' for x in categories):
        warnings.append('Some assignments do not match configured category labels; see Unmapped case details.')
    for column, dimension_rules in [('functional_area', area_rules), ('priority', priorities)]:
        if dimension_rules and eligible[column].eq('Ambiguous').any():
            warnings.append(f'Some assignments match multiple {column.replace("_", " ")} rules; see Ambiguous case details.')
    overview=_row_metrics(eligible,automation_field,automated_value,non_automated_values,include_wip,other_is_non_automated)
    if overview['Automation Planned'] is None:
        warnings.append('Automation metrics unavailable until an authoritative per-case status field and values are verified.')
    status_by_key=scope.cycles.set_index('key')['status']
    rows=[]
    labels_unavailable='Labels unavailable' in categories
    for category in CATEGORIES:
        row={column:None for column in COVERAGE_COLUMNS}
        row['Category']=category
        if rules[category] and not labels_unavailable:
            cases=eligible.loc[eligible['report_category'].eq(category)]
            row.update(_row_metrics(cases,automation_field,automated_value,non_automated_values,include_wip,other_is_non_automated))
            statuses=[status_by_key.loc[key] for key in cases['cycle_key'].drop_duplicates()]
            if statuses and all(isinstance(x,str) and x.strip() for x in statuses):
                normalized={x.strip().casefold():x.strip() for x in statuses}
                row['Status']=next(iter(normalized.values())) if len(normalized)==1 else 'Mixed'
        rows.append(row)
    details=cycle_summary(scope.cycles,eligible,include_wip)
    auto_by_cycle=[]
    for key in details['key']:
        cycle_cases=eligible.loc[eligible['cycle_key'].eq(key)]
        auto=_automatic(cycle_cases,automation_field,automated_value,non_automated_values,include_wip,other_is_non_automated)
        auto_by_cycle.append({'automation_planned':auto['Automation Planned'],
                              'automation_executed':auto['Automation Executed'],
                              'automation_passed':auto['Automation Passed'],
                              'automation_failed':auto['Automation Failed'],
                              'automation_pct':auto['Automation %'],
                              'automation_planning_pct':auto['Automation Planning Coverage %']})
    for column in ('automation_planned','automation_executed','automation_passed','automation_failed','automation_pct','automation_planning_pct'):
        details[column]=[item[column] for item in auto_by_cycle]
    return ScopeReport(scope,overview,pd.DataFrame(rows,columns=COVERAGE_COLUMNS),details,
                       eligible,excluded,tuple(warnings),include_wip,automation_field,
                       automated_value,tuple(non_automated_values),other_is_non_automated)


def grouped_breakdown(report, dimensions):
    """Group the same selected, eligible assignments for a drilldown table.

    Dimensions can be any nonempty combination of report_category,
    functional_area, priority, and cycle_key. Ambiguous, Unmapped and missing
    labels remain explicit groups, never inferred or silently dropped. Counts
    and automation use the same policy stored in the report. 'Test Runs'
    exposes the IDs contributing to each row for audit.
    """
    if not isinstance(report, ScopeReport):
        raise DataValidationError('A calculated scope report is required.')
    allowed=('report_category','functional_area','priority','cycle_key')
    if (not isinstance(dimensions,(tuple,list)) or not dimensions or
            len(dimensions) != len(set(dimensions)) or set(dimensions) - set(allowed)):
        raise DataValidationError('Choose one or more valid drilldown dimensions.')
    metrics=['Total Planned','Executed','Passed','Failed','Blocked','Not Executed',
             'Automation Planned','Automation Executed','Automation Passed','Automation Failed','Automation %',
             'Automation Planning Coverage %','Execution %']
    columns=list(dimensions)+['Test Runs']+metrics
    data=report.assignments
    if data.empty:
        return pd.DataFrame(columns=columns)
    if set(dimensions) - set(data.columns) or 'cycle_key' not in data.columns:
        raise DataValidationError('The selected reporting data lacks a drilldown dimension.')
    rows=[]
    grouper=dimensions[0] if len(dimensions)==1 else list(dimensions)
    for values, frame in data.groupby(grouper, dropna=False, sort=False):
        values=(values,) if len(dimensions)==1 else values
        row=dict(zip(dimensions,values))
        row['Test Runs']=tuple(sorted(set(frame['cycle_key'])))
        row.update(_row_metrics(frame,report.automation_field,report.automated_value,
                                report.non_automated_values,report.include_wip,report.other_is_non_automated))
        rows.append(row)
    return pd.DataFrame(rows,columns=columns)
