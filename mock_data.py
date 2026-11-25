"""Synthetic API responses used only when MOCK_MODE is enabled."""

def load_mock_data():
    cycles = [
        {'key':'DEMO-TR-1', 'summary':'XLE Sanity_Manual FW 1.2 Release R1', 'labels':['xle'], 'components':['XLE Device'], 'status':'In Progress', 'created':'2026-10-01T09:00:00Z', 'updated':'2026-11-14T12:00:00Z'},
        {'key':'DEMO-TR-2', 'summary':'XLE Automation FW 1.2 Release R1', 'labels':['xle'], 'components':['XLE Device'], 'status':'In Progress', 'created':'2026-10-01T09:00:00Z', 'updated':'2026-11-15T12:00:00Z'},
        {'key':'DEMO-TR-3', 'summary':'XFi Regression_Manual FW 2.0 Release R2', 'labels':['xfi'], 'components':['XFi Device'], 'status':'In Progress', 'created':'2026-10-02T09:00:00Z', 'updated':'2026-11-16T12:00:00Z'},
        {'key':'DEMO-TR-4', 'summary':'XFi Automation FW 2.0 Release R2', 'labels':['xfi'], 'components':['XFi Device'], 'status':'In Progress', 'created':'2026-10-02T09:00:00Z', 'updated':'2026-11-16T12:00:00Z'},
        {'key':'DEMO-TR-5', 'summary':'XLE Regression_Manual FW 1.3 Release R2', 'labels':['xle'], 'components':['XLE Device'], 'status':'In Progress', 'created':'2026-10-03T09:00:00Z', 'updated':'2026-11-16T12:00:00Z'},
    ]
    attempts = [
        {'cycle_key':'DEMO-TR-1', 'case_key':'DEMO-TC-1', 'instance_id':'a1', 'attempt_id':'a1-1', 'status':'Failed', 'executed_at':'2026-11-09T10:00:00Z'},
        {'cycle_key':'DEMO-TR-1', 'case_key':'DEMO-TC-1', 'instance_id':'a1', 'attempt_id':'a1-2', 'status':'Passed', 'executed_at':'2026-11-10T10:00:00Z'},
        {'cycle_key':'DEMO-TR-1', 'case_key':'DEMO-TC-2', 'instance_id':'a2', 'attempt_id':'a2-1', 'status':'Blocked', 'executed_at':'2026-11-11T10:00:00Z'},
        {'cycle_key':'DEMO-TR-1', 'case_key':'DEMO-TC-3', 'instance_id':'a3', 'attempt_id':'a3-1', 'status':'Not Executed', 'executed_at':''},
        {'cycle_key':'DEMO-TR-1', 'case_key':'DEMO-TC-4', 'instance_id':'a4', 'attempt_id':'a4-1', 'status':'Work in Progress', 'executed_at':'2026-11-14T10:00:00Z'},
        {'cycle_key':'DEMO-TR-2', 'case_key':'DEMO-TC-1', 'instance_id':'b1', 'attempt_id':'b1-1', 'status':'Passed', 'executed_at':'2026-11-12T10:00:00Z'},
        {'cycle_key':'DEMO-TR-2', 'case_key':'DEMO-TC-5', 'instance_id':'b2', 'attempt_id':'b2-1', 'status':'Failed', 'executed_at':'2026-11-13T10:00:00Z'},
        {'cycle_key':'DEMO-TR-3', 'case_key':'DEMO-TC-6', 'instance_id':'c1', 'attempt_id':'c1-1', 'status':'Passed', 'executed_at':'2026-11-14T10:00:00Z'},
        {'cycle_key':'DEMO-TR-3', 'case_key':'DEMO-TC-7', 'instance_id':'c2', 'attempt_id':'c2-1', 'status':'Not Executed', 'executed_at':''},
        {'cycle_key':'DEMO-TR-4', 'case_key':'DEMO-TC-8', 'instance_id':'d1', 'attempt_id':'d1-1', 'status':'Passed', 'executed_at':'2026-11-15T10:00:00Z'},
        {'cycle_key':'DEMO-TR-4', 'case_key':'DEMO-TC-9', 'instance_id':'d2', 'attempt_id':'d2-1', 'status':'Blocked', 'executed_at':'2026-11-16T10:00:00Z'},
    ]
    # Synthetic test-case labels let users try the case-label filter in mock mode.
    p0_cases = {'DEMO-TC-1', 'DEMO-TC-2', 'DEMO-TC-6'}
    for attempt in attempts:
        number = int(attempt['case_key'].rsplit('-', 1)[-1])
        attempt['case_labels'] = ['Demo Sanity' if number % 2 else 'Demo Regression']
        if attempt['case_key'] in p0_cases:
            attempt['case_labels'].append('P0_XLE')

    # Additional fabricated tracks, components and labels are for mock mode
    # only; they do not represent actual Cox project configuration.
    for track, component, start in (
        ('MAPT', 'Demo MAPT', 100), ('BBS', 'Demo BBS', 200),
        ('CBrv2', 'Demo CBrv2', 300),
    ):
        for index, kind in enumerate(('Manual', 'Automation')):
            cycle_key = f'DEMO-TR-{start + index}'
            cycles.append({
                'key': cycle_key, 'summary': f'{track} {kind} demo',
                'labels': [f'demo-{track.casefold()}'], 'components': [component],
                'status': 'In Progress', 'created': '2026-11-01T09:00:00Z',
                'updated': '2026-11-16T12:00:00Z',
            })
            for pos, status in enumerate(('Passed', 'Failed', 'Not Executed', 'Blocked')):
                case_no = start + index * 10 + pos
                attempts.append({
                    'cycle_key': cycle_key, 'case_key': f'DEMO-TC-{case_no}',
                    'instance_id': f'demo-instance-{case_no}',
                    'attempt_id': f'demo-attempt-{case_no}', 'status': status,
                    'executed_at': '' if status == 'Not Executed' else '2026-11-16T12:00:00Z',
                    'case_labels': ['Demo Sanity' if pos < 2 else 'Demo Regression'],
                })
    # Synthetic test-case workflow status is independent of run type and of
    # execution result. It exercises Done/other automation reporting offline.
    for attempt in attempts:
        number = int(attempt['case_key'].rsplit('-', 1)[-1])
        attempt['case_workflow_status'] = 'Done' if number % 2 == 0 else 'To Do'
        attempt['case_summary'] = 'Synthetic example test case'
    return cycles, attempts

