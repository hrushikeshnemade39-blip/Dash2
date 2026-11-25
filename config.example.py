"""Local configuration. Keep your real credentials in config.py only."""

# Set False after entering credentials and your track labels/components.
MOCK_MODE = True

# Jira personal access token; Jira Data Center uses bearer authentication.
JIRA_BASE_URL = "https://jira.cox.com"
JIRA_API_TOKEN = "PASTE_JIRA_TOKEN_HERE"
JIRA_USERNAME = ""
VERIFY_TLS = True
HTTP_TIMEOUT = 30
CACHE_TTL_SECONDS = 300
JIRA_PAGE_SIZE = 100

# Optional naming rules for manual/automation classification.
# Run components are selected in the dashboard when fetching; examples below are not production values.
TRACK_CONFIG = {
    "XLE": {"labels": ["xle"], "components": ["BBS_XLE"],
            "manual_keywords": ["Sanity_Manual", "Regression_Manual", "Manual"],
            "automation_keywords": ["Automation"]},
    "XFi": {"labels": ["xfi"], "components": ["XFi Device"],
            "manual_keywords": ["Manual"], "automation_keywords": ["Automation"]},
}

# Use configured run-summary and run-label keywords before the QMetry cycle type.
EXECUTION_TYPE_SOURCE = "keywords_first"  # Alternative: "qmetry_first".

# QMetry Server/Data Center 4.14 settings; no test-cycle keys are hardcoded.
CYCLE_SOURCE = "qmetry"
QMETRY_PROJECT_ID = 26100  # Confirmed for Resi and CBrv2.
IN_PROGRESS_STATUSES = ["In Progress"]
QMETRY_SETTINGS = {
    "base_url": JIRA_BASE_URL,
    "api_key": "PASTE_QMETRY_OPEN_API_KEY_HERE",
    "auth_header": "apiKey",
    "auth_prefix": "",
    "jira_token": JIRA_API_TOKEN,
    "page_size": 100,
    "timeout": HTTP_TIMEOUT,
    "verify": VERIFY_TLS,
}

# Optional settings.
WIP_COUNTS_AS_EXECUTED = False
# Not Applicable and Deferred are excluded automatically from reported metrics.
# Add only aliases confirmed by your team for other result names.
STATUS_ALIASES = {}
FIRMWARE_PATTERN = r"\bFW\s+([\w.\-]+)"
RELEASE_PATTERN = r"\bRelease\s+([\w.\-]+)"
CYCLE_URL_TEMPLATE = ""  # A verified QMetry link format, containing {cycle_key}.

# Optional: extract a cycle value from a run summary using a regular expression.
# Leave blank until the team's naming convention is confirmed.
CYCLE_SUMMARY_PATTERN = ""

# The project confirmed the linked test case's own status Done as automated.
# Missing case status is reported as N/A; it is not inferred from run type.
AUTOMATION_STATUS_FIELD = "case_workflow_status"
AUTOMATION_DONE_VALUE = "Done"
AUTOMATION_OTHER_IS_NON_AUTOMATED = True
CATEGORY_CONFLICT_POLICY = "review"  # Alternatives require team agreement.

# Only used for a separate, Jira-issue-based integration.
JIRA_PROJECT = ""
JIRA_ISSUE_TYPE = ""
