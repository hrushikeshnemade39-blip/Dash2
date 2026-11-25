"""Central, editable reporting profiles. Examples must be verified with the team.

Components identify runs. Category labels belong to individual linked cases.
Empty lists mean not configured; they must not be interpreted as zero coverage.
"""

def _unique_labels(labels):
    """Keep the first spelling of each label, comparing case-insensitively."""
    seen = set()
    result = []
    for label in labels:
        normalized = label.casefold()
        if normalized not in seen:
            seen.add(normalized)
            result.append(label)
    return result


def _cbrv2_profile(areas, components=()):
    """Build selectable category, area and priority lists from the track mapping."""
    priorities = {priority: [] for priority in ('P0', 'P1', 'P2', 'P3')}
    functional_areas = {}
    for area, labels_by_priority in areas.items():
        functional_areas[area] = []
        for priority in priorities:
            labels = labels_by_priority.get(priority, [])
            priorities[priority].extend(labels)
            functional_areas[area].extend(labels)
    priorities = {priority: _unique_labels(labels) for priority, labels in priorities.items()}
    functional_areas = {area: _unique_labels(labels) for area, labels in functional_areas.items()}
    return {
        'components': list(components),
        'categories': {
            'Sanity': list(priorities['P0']),
            'Regression': _unique_labels(priorities['P1'] + priorities['P2'] + priorities['P3']),
        },
        'functional_areas': functional_areas,
        'priorities': priorities,
    }


# Labels below are taken from the CBRV2 track mapping supplied by the team.
# Edit them here if the team's labels change. A label belongs to a priority
# because it appears under that column, even if its name has no P1 suffix.
CBRV2_AREAS = {
    'CBRV2_FW': {
        'Device Certification': {
            'P0': ['Docsis_Device_Cert_P0', 'EWAN_Device_Cert_P0'],
            'P1': ['Docsis_Device_Cert_P1', 'EWAN_Device_Cert_P1'],
            'P2': ['Docsis_Device_Cert_P2', 'EWAN_Device_Cert_P2'],
            'P3': ['Docsis_Device_Cert_P3', 'EWAN_Device_Cert_P3'],
        },
        'API': {
            'P0': ['Docsis_API_P0', 'EWAN_API_P0'],
            'P1': ['Docsis_API_P1', 'EWAN_API_P1'],
            'P2': ['Docsis_API_P2', 'EWAN_API_P2'],
            'P3': ['Docsis_API_P3', 'EWAN_API_P3'],
        },
        'Voice': {
            'P0': ['CBRV2_Voice_P0'], 'P1': ['CBRV2_Voice_P1'],
            'P2': ['CBRV2_Voice_P2'], 'P3': ['CBRV2_Voice_P3'],
        },
        'Customer Experience': {
            'P0': ['CB_Myaccount_p0_DOCSIS', 'Bizview_p0_DOCSIS',
                   'CB_Myaccount_p0_EWAN', 'Bizview_p0_EWAN'],
            'P1': ['CB_Myaccount_p1_DOCSIS', 'BizView_p1_DOCSIS',
                   'CBRV2_4332_Bizview', 'CB_Myaccount_p1_EWAN', 'BizView_p1_EWAN'],
        },
    },
    'CBRV2_Gravity': {
        'Operator Portal': {
            'P0': ['Docsis_operator_portal_P0', 'EWAN_operator_portal_P0'],
            'P1': ['Docsis_operator_portal_P1', 'EWAN_operator_portal_P1'],
            'P2': ['Docsis_operator_portal_P2', 'EWAN_operator_portal_P2'],
            'P3': ['Docsis_operator_portal_P3', 'EWAN_operator_portal_P3'],
        },
    },
    'CBRV2_Subscriber': {
        'Subscriber Portal': {
            'P0': ['Docsis_subscriber_portal_P0', 'EWAN_subscriber_portal_P0'],
            'P1': ['Docsis_subscriber_portal_P1', 'EWAN_subscriber_portal_P1'],
            'P2': ['Docsis_subscriber_portal_P2', 'EWAN_subscriber_portal_P2'],
            'P3': ['Docsis_subscriber_portal_P3', 'EWAN_subscriber_portal_P3'],
        },
    },
    'CBRV2_Mobile App': {
        'Mobile App': {
            'P0': ['Mobile_App_Docsis_P0', 'Mobile_App_EWAN_P0'],
            'P1': ['Mobile_App_Docsis_P1', 'Mobile_App_EWAN_P1'],
            'P2': ['Mobile_App_Docsis_P2', 'Mobile_App_EWAN_P2'],
            'P3': ['Mobile_App_Docsis_P3', 'Mobile_App_EWAN_P3'],
        },
    },
}

CBRV2_COMPONENTS = {
    # The team uses the same two run components across all CBrv2 tracks.
    track: ['Project_CB_Evolution', 'Project_CB Evolution']
    for track in CBRV2_AREAS
}

# Components are shared across CBrv2, so a selected run can contain cases from
# any CBrv2 track. Recognize the team's full label mapping for each track.
CBRV2_ALL_AREAS = {}
for track_areas in CBRV2_AREAS.values():
    for area, labels_by_priority in track_areas.items():
        combined = CBRV2_ALL_AREAS.setdefault(area, {})
        for priority, labels in labels_by_priority.items():
            combined[priority] = _unique_labels(combined.get(priority, []) + labels)

CBRV2_SHARED_PROFILE = _cbrv2_profile(
    CBRV2_ALL_AREAS, ['Project_CB_Evolution', 'Project_CB Evolution'])

BBS_PRIORITIES = {
    'P0': ['BBS_Sanity_XB8_Ewan', 'BBS_Sanity_EWAN', 'BBS_Sanity', 'BBS_Sanity_XB8'],
    'P1': ['P1_ewan', 'P1_PW8_ewan', 'P1_BBS', 'P1_PW8_BBS'],
    'P2': ['P2_ewan', 'P2_PW8_ewan', 'P2_BBS', 'P2_PW8_BBS'],
    'P3': ['P3_ewan', 'P3_PW8_ewan', 'P3_BBS', 'P3_PW8_BBS'],
}

# The supplied MAPT table repeats the first two labels in P0 and P1,
# and Map-T_Wireless in P2 and P3. Keep the priority overlap for review;
# the separately configured reporting categories follow the team's correction.
MAPT_PRIORITIES = {
    'P0': ['Map-T_Sanity', 'Map-T_XFI'],
    'P1': ['Map-T_Sanity', 'Map-T_XFI'],
    'P2': ['Map-T_Wireless'],
    'P3': ['Map-T_Wireless'],
}


TRACK_PROFILES = {
    'Resi': {
        'XLE': {
            'components': ['BBS_XLE'],
            'categories': {'Sanity': ['P0_XLE'], 'Regression': ['P1_XLE', 'P2_XLE', 'P3_XLE']},
            'priorities': {'P0':['P0_XLE'], 'P1':['P1_XLE'], 'P2':['P2_XLE'], 'P3':['P3_XLE']},
            'functional_areas': {},
        },
        'XFi': {
            'components': ['Project_Smart Wi-Fi'],
            'categories': {'Sanity': ['XFi_Sanity'], 'Regression': ['XFi_P1', 'XFi_P2', 'XFi_P3']},
            'priorities': {'P0':['XFi_Sanity'], 'P1':['XFi_P1'], 'P2':['XFi_P2'], 'P3':['XFi_P3']},
            'functional_areas': {},
        },
        'MAPT': {
            'components': ['Project_Broadband Syndication'],
            'categories': {'Sanity': ['Map-T_Sanity'],
                           'Regression': ['Map-T_XFI'],
                           'Interop': ['Map-T_Wireless']},
            'priorities': MAPT_PRIORITIES,
            'functional_areas': {},
        },
        'BBS': {
            'components': ['Project_Broadband Syndication'],
            'categories': {'Sanity': BBS_PRIORITIES['P0'],
                           'Regression': BBS_PRIORITIES['P1'] + BBS_PRIORITIES['P2'] + BBS_PRIORITIES['P3']},
            'priorities': BBS_PRIORITIES,
            'functional_areas': {},
        },
    },
    'CBrv2': {track: _cbrv2_profile(CBRV2_ALL_AREAS, CBRV2_COMPONENTS.get(track, ()))
              for track in CBRV2_AREAS},
}

# 'review' exposes assignments matching both categories; it does not silently
# double-count them. Once agreed, 'sanity_first' or 'regression_first' are valid.
CATEGORY_CONFLICT_POLICY = 'review'

# The team confirmed that the linked test case's own status is authoritative:
# Done = automated; any other present status is not automated. A run's
# isAutomated flag and the case's execution result are different fields.
# Missing or malformed linked-case status makes the relevant metrics N/A.
AUTOMATION_STATUS_FIELD = 'case_workflow_status'
AUTOMATION_DONE_VALUE = 'Done'

# Detail fetching is currently serial to reduce QMetry rate-limit pressure.
