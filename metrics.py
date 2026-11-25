"""Metrics count current planned cycle-instance assignments, never attempts."""
from __future__ import annotations
import pandas as pd
from data_processor import reportable_assignments

METRIC_COLUMNS = ['total_planned', 'total_executed', 'total_passed', 'total_failed', 'total_blocked', 'work_in_progress', 'not_executed', 'execution_pct', 'pass_pct']

def _percent(numerator, denominator):
    return 100.0 * numerator / denominator if denominator else 0.0

def calculate_metrics(current, include_wip=False):
    """Count latest reportable statuses; keep excluded statuses out of planned."""
    current = reportable_assignments(current)
    if current is None or len(current) == 0:
        counts = {}
        planned = 0
    else:
        counts = current['status'].value_counts().to_dict()
        planned = len(current)
    passed = int(counts.get('Passed', 0))
    failed = int(counts.get('Failed', 0))
    blocked = int(counts.get('Blocked', 0))
    wip = int(counts.get('Work in Progress', 0))
    not_executed = int(counts.get('Not Executed', 0))
    executed = passed + failed + blocked + (wip if include_wip else 0)
    if executed > planned or sum((passed, failed, blocked, wip, not_executed)) != planned:
        raise ValueError('Unrecognized execution status or invalid current-instance data.')
    return dict(total_planned=planned, total_executed=executed, total_passed=passed,
                total_failed=failed, total_blocked=blocked, work_in_progress=wip,
                not_executed=not_executed, execution_pct=_percent(executed, planned),
                pass_pct=_percent(passed, executed))

def cycle_summary(cycles, current, include_wip=False):
    """Keep zero-instance cycles visible and include their cycle metadata."""
    rows = []
    for _, cycle in cycles.iterrows():
        selected = current[current['cycle_key'] == cycle['key']]
        row = cycle.to_dict()
        row.update(calculate_metrics(selected, include_wip))
        rows.append(row)
    return pd.DataFrame(rows, columns=list(cycles.columns) + METRIC_COLUMNS)

def track_summary(cycles, current, include_wip=False):
    """Return a row per represented track and an overall total row."""
    rows = []
    tracks = list(dict.fromkeys(cycles['track'].dropna().tolist())) if len(cycles) else []
    def row_for(name, selected):
        manual = calculate_metrics(selected[selected['execution_type'] == 'Manual'], include_wip)
        automation = calculate_metrics(selected[selected['execution_type'] == 'Automation'], include_wip)
        overall = calculate_metrics(selected, include_wip)
        return dict(track=name, manual_planned=manual['total_planned'], manual_passed=manual['total_passed'],
                    automation_planned=automation['total_planned'], automation_executed=automation['total_executed'],
                    completion_pct=overall['execution_pct'])
    for track in tracks:
        rows.append(row_for(track, current[current['track'] == track]))
    rows.append(row_for('Total', current))
    return pd.DataFrame(rows, columns=['track', 'manual_planned', 'manual_passed', 'automation_planned', 'automation_executed', 'completion_pct'])

