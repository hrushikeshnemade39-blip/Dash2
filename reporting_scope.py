"""The explicit run selection is the only reporting scope.

This module does not fetch data or calculate numbers.  It validates which runs
were discovered and which have complete detail snapshots before cutting down
cycle and assignment DataFrames.  Callers must use the returned frames for
*all* calculations and exports; an empty selection is an empty reporting state.
"""
from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Iterable
import pandas as pd


class ReportingScopeError(ValueError):
    """The selected runs cannot safely be reported from this snapshot."""


@dataclass(frozen=True)
class ReportingScope:
    """Immutable wrapper around selected identities and scoped source frames."""
    keys: tuple[str, ...]
    cycles: pd.DataFrame
    assignments: pd.DataFrame

    @property
    def is_empty(self) -> bool:
        return not self.keys


def _keys(values: Iterable[str], name: str) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)) or values is None:
        raise ReportingScopeError(f'{name} must be a sequence of test-run keys.')
    try:
        items = tuple(values)
    except TypeError as exc:
        raise ReportingScopeError(f'{name} must be a sequence of test-run keys.') from exc
    if any(not isinstance(x, str) or not x.strip() or x != x.strip() for x in items):
        raise ReportingScopeError(f'{name} contains an invalid test-run key.')
    if len(set(items)) != len(items):
        raise ReportingScopeError(f'{name} contains duplicate test-run keys.')
    return items


def apply_reporting_scope(cycles: pd.DataFrame, assignments: pd.DataFrame,
                          selected_keys: Iterable[str], *,
                          loaded_keys: Iterable[str]) -> ReportingScope:
    """Return just the explicitly selected runs and their current assignments.

    `cycles` is the complete discovered run list for this fetch; `assignments`
    contains rows from fully fetched detail snapshots, possibly for a superset
    of the current selection. `loaded_keys` records the run IDs whose detail
    calls completed successfully, including a run with zero cases. A selection
    is reportable only when *all* its details are loaded. An empty selection is
    never interpreted as all runs.
    """
    if not isinstance(cycles, pd.DataFrame) or not isinstance(assignments, pd.DataFrame):
        raise ReportingScopeError('Expected run and assignment tables.')
    if 'key' not in cycles.columns or 'cycle_key' not in assignments.columns:
        raise ReportingScopeError('Run or assignment key column is missing.')
    known = _keys(cycles['key'].tolist(), 'Discovered runs')
    selected = _keys(selected_keys, 'Selected runs')
    loaded = _keys(loaded_keys, 'Loaded runs')
    known_set, loaded_set, selected_set = set(known), set(loaded), set(selected)
    if loaded_set - known_set:
        raise ReportingScopeError('Loaded details include runs outside the current discovery snapshot.')
    if selected_set - known_set:
        raise ReportingScopeError('Selection contains a run outside the current discovery snapshot.')
    # Validate the completeness marker before returning counts. A fetched empty
    # cycle is valid only when the caller explicitly marks its details loaded.
    if selected_set - loaded_set:
        raise ReportingScopeError('Selected runs have details that have not been fetched successfully.')
    if not assignments.empty:
        assignment_keys = assignments['cycle_key']
        if assignment_keys.isna().any() or not assignment_keys.isin(loaded_set).all():
            raise ReportingScopeError('Assignment rows contain missing or unverified loaded run keys.')
    scoped_cycles = cycles[cycles['key'].isin(selected_set)].copy()
    scoped_cases = assignments[assignments['cycle_key'].isin(selected_set)].copy()
    return ReportingScope(keys=selected, cycles=scoped_cycles, assignments=scoped_cases)

