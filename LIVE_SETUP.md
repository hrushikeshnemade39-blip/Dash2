# Live Jira/QMetry setup

The current application uses the QMetry Server/Data Center 4.14 Open API hosted on Jira. It discovers runs first, then fetches current linked-case records for selected runs. For the complete user workflow, filtering, metrics, exports and troubleshooting, see [README.md](README.md).

1. Keep your existing local `config.py`; never overwrite it with `config.example.py` if it already contains credentials.
2. Confirm `JIRA_BASE_URL`, the Jira bearer token, separate QMetry Open API key, `QMETRY_PROJECT_ID = 26100`, and `CYCLE_SOURCE = 'qmetry'` with your organization. Keep TLS verification enabled. Set `MOCK_MODE = False` for live requests.
3. In the dashboard select group, track and exact components, then choose **Fetch test runs**. Review the default selection before requesting details.
4. Choose **Fetch selected test run details**. Reports and exports are unavailable until all selected runs are loaded. Compare representative selected runs, labels and counts against QMetry.
5. For automation, the team confirmed the linked test-case `status.name` of `Done` means automated, while other present values mean not automated. This differs from the run workflow status and execution result. Missing case status makes relevant automation metrics unavailable; do not substitute a guessed value. Confirm the live API field and sample values with the team.

The list of example component/label profiles in `report_config.py` is a starting point and must be verified. Some track mappings are intentionally empty. The current Excel export creates a new report; it does not edit the existing Darius workbook.

If the QMetry API omits a selected run's status, the adapter attempts a documented detail lookup and reports an error if the status remains unavailable. It does not guess. If rate-limited, stop refreshing and allow the service's limit to reset. The Jira connection test checks only Jira authentication, not QMetry permissions.

