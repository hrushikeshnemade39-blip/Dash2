"""Configuration for the QA Execution Dashboard."""

# Keep mock mode enabled until the QMetry API endpoints are configured.
MOCK_MODE = False
QMETRY_PROJECT_ID = 26100

# Jira connection
JIRA_BASE_URL = "https://jira.cox.com"
JIRA_API_TOKEN = "MTUxMjE3OTQ5MzQ2Ojn9QL8nugEQunFdvFJEJzB7Kfg7"
JIRA_USERNAME = ""  # Leave blank when using a Jira bearer token.

CACHE_TTL_SECONDS = 300
HTTP_TIMEOUT = 30
JIRA_PAGE_SIZE = 100
VERIFY_TLS = True

# Replace example labels and components with your actual QMetry values.
TRACK_CONFIG = {
    "XLE": {
        "labels": ["XLE"],
        "components": ["BBS_XLE"],
        "manual_keywords": [
            "Sanity_Manual",
            "Regression_Manual",
            "Manual",
        ],
        "automation_keywords": ["Automation"],
    },
    "XFi": {
        "labels": ["xfi"],
        "components": ["XFi Device"],
        "manual_keywords": ["Manual"],
        "automation_keywords": ["Automation"],
    },

}

FIRMWARE_PATTERN = r"\bFW\s+([\w.\-]+)"
RELEASE_PATTERN = r"\bRelease\s+([\w.\-]+)"
STATUS_ALIASES = {
    "Not Completed": "Not Executed",
}
WIP_COUNTS_AS_EXECUTED = False

# These fields are used only when CYCLE_SOURCE is "jira".
JIRA_PROJECT = ""
JIRA_ISSUE_TYPE = ""

# QMetry connection
QMETRY_SETTINGS = {
    "base_url": "https://jira.cox.com",

    # Paste your new QMetry Open API key here.
    "api_key": "c665f7d3bda4bcc3e380fb9f102bd75640a65b96af8402067ab8b6046f6ebd74",

    # QMetry key and Jira token are sent as separate headers.
    "auth_header": "apiKey",
    "auth_prefix": "",
    "jira_token": JIRA_API_TOKEN,


    # These execution API settings still need to be filled in
    # using your installed QMetry version's documentation.
    "endpoint_template": "",
    "method": "GET",
    "items_path": "",
    "total_path": "",
    "offset_param": "",
    "limit_param": "",
    "page_size": 100,
    "pagination_location": "params",
    "params": {},
    "body": {},

    "field_map": {
        "case_key": "",
        "instance_id": "",
        "attempt_id": "",
        "status": "",
        "executed_at": "",
    },

    # Change only after confirming that the API returns all planned
    # assignments, including test cases that have not been executed.
    "includes_planned_unexecuted": False,

    "timeout": HTTP_TIMEOUT,
    "verify": VERIFY_TLS,
}

# Use QMetry for test-cycle discovery.
CYCLE_SOURCE = "qmetry"
IN_PROGRESS_STATUSES = ["In Progress"]

# These cycle-list API settings still need the documented endpoint
# and response field names for your installed QMetry version.
QMETRY_SETTINGS["cycle_list"] = {
    "endpoint_template": "",
    "method": "GET",
    "items_path": "",
    "total_path": "",
    "offset_param": "",
    "limit_param": "",
    "page_size": 100,
    "pagination_location": "params",
    "params": {},
    "body": {},

    "field_map": {
        "key": "",
        "summary": "",
        "status": "",
        "labels": "",
        "components": "",
        "created": "",
        "updated": "",
    },
}

# Leave blank until the correct QMetry record URL format is confirmed.
CYCLE_URL_TEMPLATE = ""