"""Create a Darius-style workbook from one already-computed reporting scope.

This module does not query Jira/QMetry or calculate totals. The caller supplies
exactly the tables used by the dashboard; separate validation prevents records
from outside the selected run IDs entering exported drilldowns.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from io import BytesIO
import math

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo


class ReportError(ValueError):
    """Cannot produce a complete, internally scoped report."""


_FILL_DARK = PatternFill('solid', fgColor='17365D')
_FILL_LIGHT = PatternFill('solid', fgColor='E9F1F8')
_BORDER = Border(bottom=Side(style='thin', color='CDD8E3'))
_HEADER_FONT = Font(color='FFFFFF', bold=True)


def _is_empty(value):
    if value is None:
        return True
    if isinstance(value, (float,)):
        return math.isnan(value)
    try:
        flag = pd.isna(value)
        return bool(flag) if isinstance(flag, bool) else False
    except (TypeError, ValueError):
        return False


def _excel_value(value):
    """Convert pandas/collection values to safe, ordinary Excel cell values."""
    if _is_empty(value):
        return None
    if isinstance(value, (tuple, list, set)):
        value = ', '.join(str(x) for x in value)
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    if isinstance(value, datetime) and value.tzinfo is not None:
        value = value.isoformat()
    elif isinstance(value, date):
        pass
    elif hasattr(value, 'item') and callable(value.item):
        try:
            value = value.item()
        except (ValueError, TypeError):
            value = str(value)
    if not isinstance(value, (str, int, float, bool, date, datetime)):
        value = str(value)
    if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@')):
        return "'" + value
    return value


def _keys(values):
    if not isinstance(values, (list, tuple)) or not values:
        raise ReportError('Select at least one test run before exporting.')
    if any(not isinstance(x, str) or not x.strip() for x in values):
        raise ReportError('Every selected test-run ID must be non-empty text.')
    ids = [x.strip() for x in values]
    if len(set(ids)) != len(ids):
        raise ReportError('Selected test-run IDs contain duplicates.')
    return ids


def _validate_scope(ids, run_details, case_details, excluded_details):
    if not isinstance(run_details, pd.DataFrame) or 'key' not in run_details.columns:
        raise ReportError('Run details must contain the selected run key column.')
    if run_details['key'].isna().any() or run_details['key'].duplicated().any():
        raise ReportError('Run details contain missing or duplicate test-run IDs.')
    if set(run_details['key']) != set(ids):
        raise ReportError('Run details must contain exactly the selected test-run IDs.')
    for label, frame in [('Test-case audit', case_details), ('Excluded assignments', excluded_details)]:
        if not isinstance(frame, pd.DataFrame) or 'cycle_key' not in frame.columns:
            raise ReportError(f'{label} must contain a cycle_key column.')
        if frame['cycle_key'].isna().any() or not set(frame['cycle_key']).issubset(set(ids)):
            raise ReportError(f'{label} contains records outside the selected test runs.')


def _validate_coverage(coverage, coverage_details):
    """Ensure the two supplied display tables agree wherever they overlap."""
    if coverage_details is None:
        return
    if not isinstance(coverage_details, pd.DataFrame) or coverage_details.empty:
        raise ReportError('The optional detailed coverage table must contain rows.')
    if 'Category' not in coverage.columns or 'Category' not in coverage_details.columns:
        raise ReportError('Both coverage tables must contain a Category column.')
    names = coverage['Category'].tolist()
    if coverage['Category'].duplicated().any() or coverage_details['Category'].duplicated().any():
        raise ReportError('Coverage table category names must be unique.')
    if names != coverage_details['Category'].tolist():
        raise ReportError('Detailed coverage categories must match the dashboard summary.')
    # Some UIs label the same count as Total and Total Planned. Check that
    # overlap too; otherwise two sheets could quietly contradict each other.
    for left, right in [('Status', 'Status'), ('Total', 'Total'),
                        ('Total', 'Total Planned'), ('Passed', 'Passed'), ('Failed', 'Failed'), ('Auto%', 'Auto%'),
                        ('Auto%', 'Automation %')]:
        if left not in coverage.columns or right not in coverage_details.columns:
            continue
        for a, b in zip(coverage[left], coverage_details[right]):
            if _is_empty(a) and _is_empty(b):
                continue
            if _is_empty(a) or _is_empty(b) or a != b:
                raise ReportError(f'Coverage summary and detail disagree for {left}.')


def _write_table(ws, frame, *, start_row=1, table_name=None, coverage_style=False):
    columns = [str(c) for c in frame.columns]
    if not columns or len(set(columns)) != len(columns):
        raise ReportError('Report table columns must be present and unique.')
    for col, title in enumerate(columns, 1):
        cell = ws.cell(start_row, col, _excel_value(title))
        cell.fill = PatternFill('solid', fgColor='FFFFFF') if coverage_style else _FILL_DARK
        cell.font = Font(color='000000', bold=True) if coverage_style else _HEADER_FONT
        if coverage_style:
            cell.border = Border(left=Side(style='thin'), right=Side(style='thin'),
                                 top=Side(style='thin'), bottom=Side(style='thin'))
        cell.alignment = Alignment(vertical='center', wrap_text=True)
    for row_no, row in enumerate(frame.itertuples(index=False, name=None), start_row + 1):
        for col_no, value in enumerate(row, 1):
            cell = ws.cell(row_no, col_no, _excel_value(value))
            cell.border = (Border(left=Side(style='thin'), right=Side(style='thin'),
                                  top=Side(style='thin'), bottom=Side(style='thin'))
                           if coverage_style else _BORDER)
            cell.alignment = Alignment(vertical='top')
    ws.freeze_panes = f'A{start_row + 1}'
    ws.auto_filter.ref = f'A{start_row}:{get_column_letter(len(columns))}{max(start_row, start_row + len(frame))}'
    ws.row_dimensions[start_row].height = 28
    for column in ws.iter_cols(min_row=start_row, max_row=max(start_row, start_row + min(len(frame), 250))):
        letter = get_column_letter(column[0].column)
        width = max((len(str(cell.value)) if cell.value is not None else 0 for cell in column), default=10)
        ws.column_dimensions[letter].width = min(52, max(14, width + 2))


def build_darius_workbook(*, group, track, selected_run_ids, source_refreshed_at,
                          coverage, run_details, case_details, excluded_details,
                          overview, warnings=(), details_complete=False,
                          coverage_details=None):
    """Return a workbook as bytes, using only data already visible in the UI.

    The caller is responsible for computing each table from the same current
    selected-run scope and for determining source freshness. The function refuses
    to export if detail retrieval is incomplete or audit rows are out of scope.
    Automation values should be None if authoritative data is unavailable; they
    are written as blanks, never inferred from names here.
    """
    ids = _keys(selected_run_ids)
    if details_complete is not True:
        raise ReportError('Test-case details must be complete for all selected runs before export.')
    if not all(isinstance(v, str) and v.strip() for v in (group, track, source_refreshed_at)):
        raise ReportError('Group, track and successful source-refresh time are required.')
    if not isinstance(coverage, pd.DataFrame) or coverage.empty:
        raise ReportError('The dashboard coverage table is required for export.')
    if not isinstance(overview, dict) or not overview:
        raise ReportError('The dashboard execution overview is required for export.')
    if not isinstance(warnings, (list, tuple)) or any(not isinstance(w, str) for w in warnings):
        raise ReportError('Report warnings must be a list of strings.')
    _validate_scope(ids, run_details, case_details, excluded_details)
    _validate_coverage(coverage, coverage_details)

    wb = Workbook()
    ws = wb.active
    ws.title = 'Darius Summary'
    ws['A1'] = 'Darius QA execution report'
    ws['A1'].font = Font(size=16, bold=True, color='17365D')
    ws['A2'] = 'Reporting date (UTC)'
    ws['B2'] = datetime.now(timezone.utc).date()
    ws['A3'], ws['B3'] = 'Track group', _excel_value(group)
    ws['A4'], ws['B4'] = 'Track', _excel_value(track)
    ws['A5'], ws['B5'] = 'Selected test runs', len(ids)
    ws['A6'], ws['B6'] = 'Oldest selected data (UTC)', _excel_value(source_refreshed_at)
    ws['A7'], ws['B7'] = 'Selected run IDs', _excel_value(', '.join(ids))
    for row in range(2, 8):
        ws.cell(row, 1).font = Font(bold=True, color='17365D')
    ws['A9'] = 'Execution overview'
    ws['A9'].font = Font(size=12, bold=True, color='17365D')
    overview_frame = pd.DataFrame([(str(k), v) for k, v in overview.items()], columns=['Metric', 'Value'])
    _write_table(ws, overview_frame, start_row=10)
    summary_header = 13 + len(overview_frame)
    title = ws.cell(summary_header, 1, 'Test Coverage (for this release)')
    title.font = Font(size=11, bold=True, color='000000')
    title.fill = PatternFill('solid', fgColor='9BBB59')
    _write_table(ws, coverage, start_row=summary_header + 1, coverage_style=True)
    if warnings:
        note_row = summary_header + len(coverage) + 4
        ws.cell(note_row, 1, 'Report notes').font = Font(bold=True, color='17365D')
        for offset, warning in enumerate(warnings, 1):
            ws.cell(note_row + offset, 1, _excel_value(warning))
    ws.freeze_panes = 'A10'
    ws.column_dimensions['A'].width = max(ws.column_dimensions['A'].width or 0, 28)
    ws.column_dimensions['B'].width = max(ws.column_dimensions['B'].width or 0, 30)

    extra_tables = []
    if coverage_details is not None:
        extra_tables.append(('Coverage Metrics', coverage_details))
    extra_tables.extend([('Test Run Details', run_details), ('Test Case Audit', case_details),
                         ('Excluded Assignments', excluded_details)])
    for title, frame in extra_tables:
        sheet = wb.create_sheet(title)
        _write_table(sheet, frame)
    out = BytesIO()
    wb.save(out)
    return out.getvalue()
