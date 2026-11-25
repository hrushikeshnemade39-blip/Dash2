"""Thread-safe, in-process TTL cache for QMetry run discovery and per-run data.

No HTTP operations happen until explicitly requested. A cache entry is only
published after the loader completes successfully. Keys are SHA-256 digests:
credentials supplied as part of connection identity never appear in the keys
or in exceptions. This cache contains sensitive business data in memory and is
not persistent; protect the app as appropriate for its deployment.
"""
from __future__ import annotations

import copy
import hashlib
import json
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from qmetry_v414_client import QMetryServer414, list_project_labels
from data_processor import filter_in_progress_cycles, prepare_data
from mock_data import load_mock_data


@dataclass(frozen=True)
class CacheResult:
    value: Any
    fetched_at: str
    from_cache: bool


@dataclass
class _Entry:
    value: Any
    fetched_at: str
    expires_at: float


class _Flight:
    def __init__(self):
        self.ready = threading.Event()
        self.result = None
        self.error = None


class SnapshotCache:
    """A bounded in-memory cache with per-key single-flight request sharing."""

    def __init__(self, ttl_seconds=300, max_entries=512, clock=time.monotonic):
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, (int, float)) or ttl_seconds <= 0:
            raise ValueError('Cache TTL must be a positive number.')
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries < 1:
            raise ValueError('Cache maximum entries must be a positive integer.')
        self.ttl_seconds = float(ttl_seconds)
        self.max_entries = max_entries
        self._clock = clock
        self._lock = threading.RLock()
        self._entries = OrderedDict()
        self._flights = {}
        self._generation = 0

    @staticmethod
    def _key(namespace, identity):
        # Do not include supplied data in the error or a persisted key. The
        # digest incorporates auth values so changing users cannot reuse an
        # earlier user's visibility-limited response.
        try:
            encoded = json.dumps([namespace, identity], sort_keys=True, separators=(',', ':'),
                                 ensure_ascii=False, allow_nan=False).encode('utf-8')
        except (TypeError, ValueError) as exc:
            raise ValueError('Cache identity must contain JSON-compatible values.') from exc
        return hashlib.sha256(encoded).hexdigest()

    def clear(self):
        """Invalidate completed values and prevent older in-flight writes."""
        with self._lock:
            self._generation += 1
            self._entries.clear()

    def get_or_load(self, namespace: str, identity: Any, loader: Callable[[], Any]) -> CacheResult:
        if not isinstance(namespace, str) or not namespace:
            raise ValueError('Cache namespace must be nonempty text.')
        key = self._key(namespace, identity)
        with self._lock:
            now = self._clock()
            entry = self._entries.get(key)
            if entry is not None and now < entry.expires_at:
                self._entries.move_to_end(key)
                return CacheResult(copy.deepcopy(entry.value), entry.fetched_at, True)
            self._entries.pop(key, None)
            generation = self._generation
            flight_key = (generation, key)
            flight = self._flights.get(flight_key)
            owner = flight is None
            if owner:
                flight = _Flight()
                self._flights[flight_key] = flight
        if not owner:
            flight.ready.wait()
            if flight.error is not None:
                raise flight.error
            result = flight.result
            return CacheResult(copy.deepcopy(result.value), result.fetched_at, True)
        try:
            value = copy.deepcopy(loader())
            fetched_at = datetime.now(timezone.utc).isoformat(timespec='seconds')
            result = CacheResult(value, fetched_at, False)
            with self._lock:
                if generation == self._generation:
                    self._entries[key] = _Entry(copy.deepcopy(value), fetched_at,
                                                self._clock() + self.ttl_seconds)
                    self._entries.move_to_end(key)
                    while len(self._entries) > self.max_entries:
                        self._entries.popitem(last=False)
                flight.result = result
            return CacheResult(copy.deepcopy(value), fetched_at, False)
        except BaseException as exc:
            flight.error = exc
            raise
        finally:
            with self._lock:
                self._flights.pop(flight_key, None)
                flight.ready.set()


class CachedQMetrySnapshots:
    """Two-phase QMetry access; details cache is partitioned by individual run.

    Construct once per process or Streamlit cached resource. Configure TTL from
    application settings, and use `clear` for explicit force refresh. API
    failures propagate and never become cached zero counts or partial reports.
    """

    def __init__(self, ttl_seconds=300, max_entries=512, adapter_factory=QMetryServer414):
        self.cache = SnapshotCache(ttl_seconds, max_entries)
        self.adapter_factory = adapter_factory
        # Requests sessions are reused only within the same thread and
        # credential-scoped identity. A session is never shared across threads.
        self._local = threading.local()

    def clear(self):
        self.cache.clear()

    def project_labels(self, settings, project_id, *, mock=False):
        """Retrieve project label suggestions once per credential-scoped TTL.

        In mock mode, derive suggestions only from explicitly synthetic data.
        Project-wide labels are suggestions and may be used by other assets.
        """
        identity = {'settings': dict(settings), 'project_id': project_id, 'mock': bool(mock)}
        def load():
            if not mock:
                return list_project_labels(settings, project_id)
            _, rows = load_mock_data()
            names = {}
            for row in rows:
                for name in row.get('case_labels') or []:
                    if isinstance(name, str) and name.strip():
                        names.setdefault(name.strip().casefold(), name.strip())
            return sorted(names.values(), key=str.casefold)
        return self.cache.get_or_load('project-labels', identity, load)

    def _adapter(self, identity, project_id, track_config, statuses):
        adapters = getattr(self._local, 'adapters', None)
        if adapters is None:
            adapters = self._local.adapters = OrderedDict()
        key = SnapshotCache._key('authenticated-adapter', identity)
        if key not in adapters:
            adapters[key] = self.adapter_factory(identity['settings'], project_id, track_config, statuses)
            if len(adapters) > 8:
                _, old = adapters.popitem(last=False)
                session = getattr(old, 'session', None)
                if session is not None:
                    session.close()
        adapters.move_to_end(key)
        return adapters[key]

    @staticmethod
    def _identity(settings, project_id, track_config, statuses):
        # Include complete settings and credentials in the *hashed* identity to
        # isolate instances/users and changes in requested policy. No raw key is
        # stored in the cache key itself or returned to caller.
        snapshot_settings = dict(settings)
        snapshot_settings['fetch_history'] = False
        return {'settings': snapshot_settings, 'project_id': project_id,
                'track_config': track_config, 'statuses': statuses}

    def discover(self, settings, project_id, track_config, statuses):
        identity = self._identity(settings, project_id, track_config, statuses)
        def load():
            adapter = self._adapter(identity, project_id, track_config, statuses)
            return adapter.discover_cycles()
        return self.cache.get_or_load('run-discovery', identity, load)

    def run_details(self, settings, project_id, track_config, statuses, cycle):
        identity = self._identity(settings, project_id, track_config, statuses)
        identity['cycle'] = cycle
        def load():
            connection_identity = {key: value for key, value in identity.items() if key != 'cycle'}
            adapter = self._adapter(connection_identity, project_id, track_config, statuses)
            return adapter.fetch([cycle])
        return self.cache.get_or_load('run-current-results', identity, load)

    def normalized_run(self, settings, project_id, track_config, statuses, cycle, *,
                       status_aliases=None, firmware_pattern='', release_pattern='',
                       execution_type_source='keywords_first'):
        """Load and normalize one run, caching both steps independently.

        The content digest prevents normalized records being reused if a
        refresh obtains different data in the same timestamp second. The
        reported time always comes from the underlying API/mock snapshot.
        """
        details = self.run_details(settings, project_id, track_config, statuses, cycle)
        try:
            canonical = json.dumps(details.value, sort_keys=True, separators=(',', ':'),
                                   ensure_ascii=False, allow_nan=False).encode('utf-8')
        except (ValueError, TypeError) as exc:
            raise ValueError('Current execution data must be JSON-compatible.') from exc
        identity = self._identity(settings, project_id, track_config, statuses)
        identity.update({'cycle': cycle, 'rows_digest': hashlib.sha256(canonical).hexdigest(),
                         'status_aliases': status_aliases or {}, 'firmware_pattern': firmware_pattern,
                         'release_pattern': release_pattern,
                         'execution_type_source': execution_type_source})
        def load():
            return prepare_data([cycle], details.value, track_config, status_aliases=status_aliases,
                                firmware_pattern=firmware_pattern, release_pattern=release_pattern,
                                execution_type_source=execution_type_source)
        normalized = self.cache.get_or_load('normalized-run', identity, load)
        return CacheResult(normalized.value, details.fetched_at, details.from_cache and normalized.from_cache)

    def selected_details(self, settings, project_id, track_config, statuses, cycles):
        """Return successful per-run CacheResult records; reject duplicate keys.

        If any selected run raises, propagate the failure and return no report.
        Previously fetched complete runs remain cached for a later retry. Empty
        selection returns {} and must be rendered as an empty reporting state.
        """
        keys = []
        for cycle in cycles:
            if not isinstance(cycle, dict) or not isinstance(cycle.get('key'), str) or not cycle['key'].strip():
                raise ValueError('Every selected test run needs a valid key.')
            keys.append(cycle['key'])
        if len(set(keys)) != len(keys):
            raise ValueError('Selected test-run keys must be unique.')
        result = {}
        for cycle in cycles:
            result[cycle['key']] = self.run_details(settings, project_id, track_config, statuses, cycle)
        return result


class MockSnapshotAdapter:
    """Explicit development-only source; never reads production credentials."""

    def __init__(self, settings, project_id, track_config, statuses):
        self.track_config = track_config
        self.statuses = statuses
        self.include_all_cycle_statuses = settings.get('include_all_cycle_statuses', False)

    def discover_cycles(self):
        cycles, _ = load_mock_data()
        selected = []
        filtered = cycles if self.include_all_cycle_statuses else filter_in_progress_cycles(cycles, self.statuses)
        for cycle in filtered:
            if not isinstance(cycle.get('status'), str) or not cycle['status'].strip():
                raise ValueError('A test run has no explicit status; cannot discover it safely.')
            available = {field: {str(x).casefold() for x in cycle.get(field, [])}
                         for field in ('labels', 'components')}
            if any(any(str(value).casefold() in available[field]
                       for field in ('labels', 'components') for value in rules.get(field, []))
                   for rules in self.track_config.values()):
                selected.append(cycle)
        return selected

    def fetch(self, cycles):
        _, rows = load_mock_data()
        keys = {cycle['key'] for cycle in cycles}
        return [row for row in rows if row.get('cycle_key') in keys]
