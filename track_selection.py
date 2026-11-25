"""Construct runtime discovery rules without guessing production component names."""

TRACK_HIERARCHY = {
    'Resi': ('MAPT', 'BBS', 'XLE', 'XFi'),
    'CBrv2': ('CBrv2',),
}


def build_selection_track_config(family, track, components, *, hierarchy=None,
                                 manual_keywords=None, automation_keywords=None):
    """Classify cycles by the user's explicit family, track and components.

    Each component is matched exactly, case-insensitively, against a cycle's
    component names; multiple selected components use OR. Selecting one track
    is a deliberate assignment, not an inference from a component name.
    """
    groups = TRACK_HIERARCHY if hierarchy is None else hierarchy
    if not isinstance(groups, dict) or family not in groups or track not in groups[family]:
        raise ValueError('Choose a track belonging to the selected group.')
    if not isinstance(components, (list, tuple)):
        raise ValueError('Choose at least one component.')
    unique = {}
    for component in components:
        if not isinstance(component, str) or not component.strip():
            raise ValueError('Component names must be nonempty strings.')
        value = component.strip()
        unique.setdefault(value.casefold(), value)
    if not unique:
        raise ValueError('Choose at least one component.')
    return {track: {
        'labels': [],
        'components': list(unique.values()),
        'manual_keywords': list(manual_keywords if manual_keywords is not None else ('Manual',)),
        'automation_keywords': list(automation_keywords if automation_keywords is not None else ('Automation',)),
    }}
