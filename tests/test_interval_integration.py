from datecode.entry import app
from datecode.pipeline import execute, open_fixture, preview

ROUTE = '/api/datecode'


def _live_record(entries):
    return next(row for row in entries if row['day'] >= 88)


def test_interval_catalogue_and_per_record_sources_are_exposed():
    result = preview()
    stage4 = result['sections'][4]
    catalogue = [row for row in stage4['records'] if row.get('层键')]
    assert {row['层键'] for row in catalogue} == {'all_shift', 'speed', 'glare', 'speed_glare'}
    assert all('实测覆盖率' in row and '可用' in row and '说明' in row for row in catalogue)
    source_rows = [row for row in stage4['records'] if row.get('区间上下沿')]
    assert len(source_rows) == len(result['rows'])
    for row in result['rows']:
        assert row['interval_source'] and row['interval_reason']


def test_missing_condition_measurement_routes_to_manual_review():
    dataset = open_fixture()
    entries = [dict(row) for row in dataset['records']]
    target = _live_record(entries)
    del target['specular']
    result = execute(entries)
    ticket = next(row for row in result['rows'] if row['key'] == target['key'])
    assert ticket['state'] == '人工判读'
    assert ticket['reason'] == 'INTERVAL_UNAVAILABLE'
    assert ticket['interval_source'] == 'unavailable'
    assert 'specular' in ticket['unmeasured']


def test_live_and_replay_labels_cannot_enter_calibration():
    dataset = open_fixture()
    before = preview()
    entries = [dict(row) for row in dataset['records']]
    for row in entries:
        if row['day'] >= 65:  # 回放窗与当班窗标签全部污染
            row['outcome'] = 999.0
            row['observed'] = True
            row['result_day'] = row['day'] + 1
    after = execute(entries)
    plan_before = {x['key']: (x['interval_source'], x['state'], x['reason'], x['interval'])
                   for x in before['rows']}
    plan_after = {x['key']: (x['interval_source'], x['state'], x['reason'], x['interval'])
                  for x in after['rows']}
    assert plan_before == plan_after


def test_overview_http_still_serves_interval_evidence():
    payload = app.test_client().get(ROUTE + '/overview').get_json()
    stage4 = payload['sections'][4]
    assert any(row.get('层键') == 'all_shift' for row in stage4['records'])
    assert all('interval_source' in row for row in payload['rows'])


def test_empty_mature_window_still_returns_422():
    response = app.test_client().post(ROUTE + '/run', json={'records': [{}]})
    assert response.status_code == 422
