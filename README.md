# QA Execution Dashboard — selected-run Darius coverage

Local Python/Streamlit dashboard for QMetry Server/Data Center 4.14. The selected test runs define every metric and export. The app supports Resi (XLE, XFi, MAPT, BBS) and CBrv2 (CBRV2_FW, CBRV2_Gravity, CBRV2_Subscriber, CBRV2_Mobile App). Both use the configured project ID; the known initial value is 26100.

## Defects dashboard

Use the sidebar **Dashboard** selector to switch between execution and defects. The defects view defaults to Jira project `PELB` (or optional `DEFECT_JIRA_PROJECT` in local config) and selects all known track components initially. Defect component choices are independent of execution dashboard selections and can be changed, loaded, or typed in the defects view. Multiple selected components are alternatives; multiple selected labels are alternatives. If both fields are populated, a defect must match each field. The Jira issue type defaults to `Bug` and can be changed.

Total counts all matching defects. Open counts only Jira statuses `Open` and `New`. Customer-impact counts issues having the Jira component `Customer Impact` (exact match ignoring case); the component can be changed on the page. This component identifies impact within the selected track scope and is not added to the track filter. The **Customer-impact period** option changes only that metric: in six-month mode, any comment updated within the past six calendar months qualifies. Total and open remain based on all matching defects. When switching to six-month mode, click Fetch defects to retrieve comments; the customer-impact count remains N/A until those details are ready. Jira permissions control which issues and comments are visible.

Use the defect table selector to see all matching defects, open defects, or customer-impact defects in the chosen period. Issue keys open their Jira pages. **Download displayed defects CSV** downloads the currently displayed rows with the issue key and link. Results are cached in memory using the configured TTL and credential-scoped keys; **Refresh defects from Jira** clears the defect cache and queries Jira again. Search and comment pagination errors are shown rather than silently treating missing pages as zero.

## Update an existing installation

Stop Streamlit with Ctrl+C. Copy all source files from the new release into the existing dashboard folder, replacing files with the same names. **Keep your existing `config.py`, `.venv`/`.venv312` and `.qa_dashboard_filters.json`**. The release does not contain those items. In VS Code PowerShell, from the dashboard folder:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run app.py
```

If your environment is named `.venv312`, replace `.venv` above with `.venv312`. Never commit or share `config.py` or tokens.

## New Windows installation

```powershell
Copy-Item config.example.py config.py
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run app.py
```

Only copy the template if `config.py` does not already exist. Enter the Jira PAT and QMetry Open API key locally in `config.py`. Set `MOCK_MODE = True` for synthetic data, or `False` for live data, and keep `CYCLE_SOURCE = 'qmetry'`. In mock mode all results are synthetic. Use a machine with approved Jira network access for live mode.

## Workflow

1. Select the group, track and component(s). Sanity and Regression label controls are available immediately, before fetching details; you can use the supplied profile labels, add your own, or load project labels. All CBrv2 tracks default to both `Project_CB_Evolution` and `Project_CB Evolution`; because these components are shared, select the relevant runs for the chosen track. All standard CBrv2 labels are always included across CBrv2 tracks, even with older saved filters or local profile overrides; you can add other labels in the controls.
2. Leave **Only in-progress runs** selected, or clear it to discover runs with other explicitly returned workflow statuses. Click **Fetch test runs**. This discovers run metadata only: it does not fetch all linked cases.
3. All discovered runs are selected initially. Check or uncheck individual test runs in the table, or use **Select all test runs**, **Select all visible runs**, or **Deselect all runs**. The first selects every fetched run, including those hidden by list filters. List-search filters do not secretly change selection. The visible reporting scope and run IDs show exactly what is selected.
4. Click **Fetch selected test run details**. Only selected runs are requested; cached per-run results may be reused. If any selected run is missing or a request fails, the app withholds all report metrics until the selection is complete. Deselecting a loaded run recomputes without API calls. Adding a not-yet-loaded run requires Fetch selected test run details; no partial report is presented as complete. An empty selection is an empty reporting state.
5. Adjust Sanity and Regression test-case labels as needed. Changes operate on already loaded records. Save a named filter if desired; it is stored locally and does not contain credential fields. Loading a saved filter restores its saved labels and runs, so an older saved filter may need to be updated and saved again to include new defaults. Loading a filter requires discovering runs and fetching any needed details again.
6. The **Test coverage summary** includes Total, Passed, Failed and Auto%. Open **Detailed execution metrics** and **Test-case drilldown** for additional counts and unmapped/ambiguous assignments. Select **Prepare Darius Excel report**, then download the generated workbook. It uses the identical selected-run dashboard tables. A changed selection, labels or data requires preparing a new workbook; an old download is not shown for a changed scope.

The Excel export creates a new standalone report containing the visible coverage, detailed coverage, run IDs and audit data. It does not edit or preserve an existing Darius workbook. The original template and cell mapping were not supplied; do not assume existing workbook layout/formulas have been updated.

## Counting rules

- Counts represent distinct current QMetry planned assignments per run (`cycle_key` + `testCycleTestCaseMapId`), not globally unique test cases. The same case in two selected runs is two assignments. Repeat attempts do not add planned assignments. `Not Applicable` and `Deferred` current results are excluded after choosing the current result, and remain in an audit list.
- Executed = Passed + Failed + Blocked, with Work in Progress only if explicitly configured. Planned includes applicable unexecuted assignments. Execution % = Executed / Planned × 100. Percentage with a zero denominator is N/A.
- **Automation Planned** means a linked test case whose own QMetry test-case `status.name` is `Done`. The team confirmed any other *present* test-case status is not automated. A missing, blank or malformed status makes affected automation metrics N/A, not zero. The test-case status, run workflow status, run automation flag and case execution result are distinct fields.
- When the linked status is absent, the adapter attempts a bounded batch lookup only when it has the test case's explicit ID, project and version. It accepts a recovered status only when those identifiers and the version match. A missing or unverifiable value stays N/A. Use **Review test cases with unavailable automation status** to see the affected selected run and case IDs or download them as CSV.
- Automation Executed counts executed assignments among Automation Planned, including Blocked. Auto% = (automated Passed + automated Failed) / Total Planned × 100, separately within each category and for the selected scope overall; Blocked and Work in Progress do not contribute to the Auto% numerator. Automation Planning Coverage % = Automation Planned / Total Planned × 100, reported separately. Unmapped or ambiguous cases remain in the overview and are shown separately in the category breakdown; they are not guessed into Sanity or Regression.
- Sanity and Regression classify individual test-case labels using exact, case-insensitive matches. Multiple labels within a category use OR. By default a case matching both is flagged Ambiguous, shown in drilldown and not counted in both categories. Unmapped cases are visible. If labels are unavailable, affected category totals are N/A rather than incomplete counts. Change the conflict policy only with an agreed team rule.
- Selected runs are the only report scope. Empty selection never means all. All run details must be fetched successfully before any report/export. Report timestamps show when each source run was fetched, not when the table was recalculated. Your API account's permissions still determine which data it can see; reconcile representative results with QMetry.

## Configuration

`report_config.py` contains track groups, track names, components, category labels, functional-area/priority mappings and conflict policy. The supplied CBrv2 table maps P0 labels to Sanity and P1–P3 labels to Regression across every CBrv2 track. A case matches when any of its labels matches a configured label, ignoring case; additional unrelated labels do not prevent a match. A case with both Sanity and Regression labels remains Ambiguous for review, while unavailable label data stays unavailable. Other labels, such as `CBRV2_IPERF_MTU`, do not automatically identify a category. To add a track, add it under the desired group in `TRACK_PROFILES` with `components`, `categories`, optional `functional_areas` and `priorities`; no code change to the API engine is required. Alternatively, define `TRACK_REPORT_PROFILES` in local `config.py` to retain custom mappings during application updates. CBrv2's standard mappings remain included alongside custom mappings. Use exact names from QMetry; empty lists mean not yet configured.

MAPT defaults classify `Map-T_Sanity` as Sanity, `Map-T_XFI` as Regression, and `Map-T_Wireless` as Interop. The supplied priority table repeats these labels across priorities, so priority matches remain Ambiguous where applicable. Cases with labels from multiple reporting categories continue to be flagged for review under the default conflict policy. Existing saved filters or local profile overrides may retain older label choices and can be updated separately.

`config.py` contains credentials, connection URL, project ID, caching and reporting options. Work In Progress inclusion stays configurable through `WIP_COUNTS_AS_EXECUTED`; other QMetry result aliases can be configured in `STATUS_ALIASES`. `Not Applicable` and `Deferred` always remain excluded even if an old alias maps them elsewhere. `CATEGORY_CONFLICT_POLICY` can be `review` (default), `sanity_first` or `regression_first` if the business agrees.

## Performance and failures

The app caches discovery and normalized linked-case data separately by run, source credentials and relevant configuration, with a default five-minute TTL. No API requests are sent on simple selection changes; the data retrieval button uses valid per-run cached entries where available. Detail fetch is intentionally serial to reduce rate-limit pressure. Optional status recovery makes at most four additional paginated batch requests per run fetch, with a short timeout; after a lookup error it temporarily stops optional requests. The API pagination and explicit source-count checks remain enabled. Force refresh clears caches and requires fetching again. Snapshot times can differ by run; this is not an atomic server-side snapshot. Stale session data is labelled with source timestamps and a warning after TTL expiration.

A synthetic benchmark on the development machine, 50 runs × 200 assignments (10,000 rows), measured median cached **scope plus coverage computation** across five trials at approximately **0.029 seconds for two selected runs** and **0.447 seconds for all 50**. This excludes UI rendering, Excel creation, API calls, network, QMetry latency and concurrency; it is not a client or production guarantee. Re-run `python benchmarks/benchmark_cached.py` locally to measure that machine. No live Cox benchmark was performed.

The cycle-status lookup fallback and Not Applicable/Deferred fixes remain. If a matching run's status is still unavailable after the detail lookup, that run is excluded rather than assumed to be In Progress; the page lists excluded run IDs, and reports cover the remaining selected runs. HTTP 429 indicates rate limiting; avoid repeated refreshes and contact the administrator if persistent. Authentication, permission and connection failures are not converted into zero counts. Unavailable case labels or case status remain N/A in affected metrics; unmatched cases remain visible in the drilldown without a routine warning banner.

## Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe benchmarks\benchmark_cached.py
```

Tests use synthetic API responses and include selecting two runs out of 50, changing selection without fetching, an empty selection, source failure, automation calculations, exclusions, pagination and Excel/screen parity. They do not establish live Cox data completeness.


