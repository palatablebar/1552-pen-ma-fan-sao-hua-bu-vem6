from dataclasses import replace

import pytest

from datecode.camera_backlog.contracts import Policy, RISK_CUTOFF
from datecode.camera_backlog.service import recommend
from datecode.rescan_quality.contracts import Assessment
from datecode.rescan_quality.service import (assess_point, assess_predictions,
                                             prepare_interval_registry)
from datecode.rescan_quality.strata import (ALL_SHIFT, GLARE, SPEED, SPEED_GLARE,
                                            operating_conditions, select_interval)

# (speed, head_gap, ink_age, film_tension, specular, frames)
REGULAR = (90.0, 6.0, 30.0, 120.0, 20.0, 40.0)
HIGH_SPEED = (180.0, 6.0, 30.0, 120.0, 20.0, 40.0)
GLARE_ONLY = (90.0, 6.0, 30.0, 120.0, 55.0, 40.0)
BOTH = (180.0, 6.0, 30.0, 120.0, 55.0, 40.0)


def calibrated(point, score, outcome):
    return replace(point, key=f'CAL-{id(point)}-{score}-{outcome}', score=float(score),
                   outcome=float(outcome), observed=True, missing=())


def build(points, coverage=.85):
    return prepare_interval_registry(points, coverage=coverage)


def make_members(base, prediction, pairs):
    return [calibrated(replace(prediction, input_values=base), score, outcome)
            for score, outcome in pairs]


def test_registry_uses_only_mature_calibration_outcomes(prediction):
    # 右截尾（observed=False）与缺实绩单据不得进入任何区间层
    mature = make_members(REGULAR, prediction, [(10, 10), (11, 11), (12, 12), (9, 9)])
    censored = replace(prediction, key='CENSOR', outcome=0.0, observed=False,
                       input_values=HIGH_SPEED, score=12.0)
    open_row = replace(prediction, key='OPEN', outcome=None, observed=True,
                       input_values=HIGH_SPEED, score=12.0)
    registry = build([*mature, censored, open_row])
    assert registry.band(SPEED).size == 0
    assert registry.band(ALL_SHIFT).size == 4


def test_registry_rejects_invalid_coverage(prediction):
    with pytest.raises(ValueError, match='区间比例'):
        prepare_interval_registry([], coverage=1.0)


def test_high_speed_and_glare_strata_are_detected(prediction):
    assert operating_conditions(replace(prediction, input_values=HIGH_SPEED)) == (SPEED,)
    assert operating_conditions(replace(prediction, input_values=GLARE_ONLY)) == (GLARE,)
    assert operating_conditions(replace(prediction, input_values=BOTH)) == (SPEED, GLARE)
    assert operating_conditions(replace(prediction, input_values=REGULAR)) == ()


def test_single_condition_falls_back_to_all_shift_when_thin(prediction):
    # 高速层实绩不足时，高速单回退全班带，而不是使用宽反光/其他层
    members = make_members(REGULAR, prediction,
                           [(8, 8), (9, 9), (10, 10), (11, 11), (12, 12), (10, 14)])
    registry = build(members)
    assert registry.band(SPEED).eligible is False
    live = replace(prediction, key='LIVE-HS', input_values=HIGH_SPEED, score=10.0, outcome=None)
    selection = select_interval(live, registry)
    assert selection.source == ALL_SHIFT
    assert SPEED in selection.chain and selection.chain[-1] == ALL_SHIFT


def test_combined_stratum_falls_back_when_coverage_misses_target(prediction):
    # 组合层交叉核验折出现出带实绩，独立覆盖率低于 0.8，必须兜回全班带
    bad_combined = make_members(BOTH, prediction,
                                [(10, 10)] * 12 + [(8, 24), (8, 22)])
    regular = make_members(REGULAR, prediction,
                           [(10, 10), (11, 11), (12, 12), (9, 9), (10, 10)])
    registry = build([*bad_combined, *regular])
    combined = registry.band(SPEED_GLARE)
    assert combined.eligible is False and combined.coverage is not None
    assert combined.coverage < 0.8
    live = replace(prediction, key='LIVE-BOTH', input_values=BOTH, score=9.0, outcome=None)
    selection = select_interval(live, registry)
    assert selection.source == ALL_SHIFT
    assert '回退全班带' in selection.reason


def test_combined_stratum_narrow_when_coverage_target_holds(prediction):
    good = make_members(BOTH, prediction, [(10, 10)] * 14)
    registry = build(good)
    combined = registry.band(SPEED_GLARE)
    assert combined.eligible is True and combined.coverage >= 0.8
    live = replace(prediction, key='LIVE-BOTH', input_values=BOTH, score=10.0, outcome=None)
    assert select_interval(live, registry).source == SPEED_GLARE


def test_missing_condition_measurement_forces_manual_review(prediction):
    members = make_members(REGULAR, prediction,
                           [(10, 10), (11, 11), (12, 12), (9, 9), (10, 10)])
    registry = build(members)
    live = replace(prediction, key='LIVE-MISS', input_values=BOTH,
                   missing=('specular',), score=10.0, outcome=None)
    selection = select_interval(live, registry)
    assert selection.eligible is False and selection.source == 'unavailable'
    assessed = assess_point(live, registry)
    assert assessed.uncertain is True and assessed.upper is None


def test_no_effective_interval_forces_manual_review(prediction):
    # 校准窗没有任何成熟实绩：全班带也不可用
    registry = build([])
    live = replace(prediction, key='LIVE-EMPTY', input_values=REGULAR, score=10.0, outcome=None)
    assessed = assess_point(live, registry)
    assert assessed.uncertain is True and assessed.lower is None and assessed.upper is None
    decision = recommend(assessed, frozenset(), Policy.select(12, 'balanced'))
    assert decision.state == '人工判读' and decision.reason == 'INTERVAL_UNAVAILABLE'


def test_interval_disposition_uses_raw_bounds_not_display_rounding(prediction):
    members = make_members(REGULAR, prediction,
                           [(10, 10), (11, 11), (12, 12), (9, 9), (10, 10), (11, 13)])
    registry = build(members)
    policy = Policy.select(12, 'balanced')
    band = registry.band(ALL_SHIFT)
    scale = max(1.0, REGULAR[5] ** 0.5)
    half_width = band.outer * scale

    def decide(score):
        live = replace(prediction, key=f'LIVE-{score}', input_values=REGULAR,
                       score=score, outcome=None)
        return recommend(assess_point(live, registry), frozenset(), policy)

    # 上沿未达阈值 → 观察（原始浮点比较，不靠展示舍入）
    under = decide(RISK_CUTOFF - half_width - 0.5)
    assert under.state == '观察' and under.reason == 'BELOW_TRIGGER'
    # 下沿达到阈值（inner=0 时下沿即估计）→ 候选派单
    above = decide(RISK_CUTOFF + 0.5)
    assert above.state == '候选' and above.reason == 'INTERVAL_ABOVE_TRIGGER'
    # 区间跨线：估计在阈值下方、上沿在阈值上方 → 人工判读
    crossing = decide(RISK_CUTOFF - half_width / 2)
    assert crossing.state == '人工判读' and crossing.reason == 'INTERVAL_CROSSES'


def test_display_rounding_cannot_change_disposition(prediction):
    # 上沿真值低于阈值，但保留两位小数后恰好显示为 12.00；处置必须仍为观察
    members = make_members(REGULAR, prediction,
                           [(10, 10), (11, 11), (12, 12), (9, 9), (10, 10), (11, 13)])
    registry = build(members)
    band = registry.band(ALL_SHIFT)
    scale = max(1.0, REGULAR[5] ** 0.5)
    # 令上沿 = 11.996（显示 12.00），下沿随 inner=0 等于估计
    target_upper = 11.996
    score = target_upper - band.outer * scale
    live = replace(prediction, key='LIVE-ROUND', input_values=REGULAR, score=score, outcome=None)
    assessed = assess_point(live, registry)
    assert assessed.upper < RISK_CUTOFF
    assert f'{assessed.upper:.2f}' == '12.00'
    decision = recommend(assessed, frozenset(), Policy.select(12, 'balanced'))
    assert decision.state == '观察' and decision.reason == 'BELOW_TRIGGER'


def test_hard_pause_still_precedes_interval_review(prediction):
    members = make_members(REGULAR, prediction,
                           [(10, 10), (11, 11), (12, 12), (9, 9), (10, 10)])
    registry = build(members)
    # 命中 CAMERA_SPOT：specular>=56 且 frames<=17
    pause_values = (90.0, 6.0, 30.0, 120.0, 60.0, 12.0)
    live = replace(prediction, key='LIVE-PAUSE', input_values=pause_values, score=20.0, outcome=None)
    assessed = assess_point(live, registry)
    decision = recommend(assessed, frozenset(), Policy.select(12, 'balanced'))
    assert decision.state == '暂停' and decision.reason == 'CAMERA_SPOT'


def test_out_of_domain_review_unchanged(prediction):
    members = make_members(REGULAR, prediction,
                           [(10, 10), (11, 11), (12, 12), (9, 9), (10, 10)])
    registry = build(members)
    live = replace(prediction, key='LIVE-OOD', input_values=REGULAR, score=20.0, outcome=None)
    assessed = assess_point(live, registry)
    decision = recommend(assessed, {live.key}, Policy.select(12, 'balanced'))
    assert decision.state == '人工判读' and decision.reason == 'OUT_OF_REFERENCE'


def test_batch_assessment_carries_interval_evidence(prediction):
    # 仅提供常规实绩：各工况层均不足，所有当班单统一兜回全班带
    members = make_members(REGULAR, prediction,
                           [(10, 10), (11, 11), (12, 12), (9, 9), (10, 10)])
    registry = build(members)
    lives = [replace(prediction, key=f'LIVE-{i}', input_values=values, score=10.0, outcome=None)
             for i, values in enumerate((REGULAR, HIGH_SPEED, GLARE_ONLY, BOTH))]
    assessed = assess_predictions(lives, registry)
    assert [item.interval.source for item in assessed] == [ALL_SHIFT] * 4
    assert all(item.estimate == 10.0 for item in assessed)
    assert all(isinstance(item, Assessment) for item in assessed)
    assert all(item.interval is not None for item in assessed)


def test_glare_only_uses_glare_band_when_available(prediction):
    glare_members = make_members(GLARE_ONLY, prediction,
                                 [(10, 10), (11, 11), (12, 12), (10, 12), (11, 10)])
    regular = make_members(REGULAR, prediction,
                           [(10, 10), (11, 11), (12, 12), (9, 9), (10, 10)])
    registry = build([*glare_members, *regular])
    live = replace(prediction, key='LIVE-G', input_values=GLARE_ONLY, score=10.0, outcome=None)
    assert select_interval(live, registry).source == GLARE


def test_threshold_boundary_uses_exact_float_comparison(prediction):
    # 零残差校准 → 误差带宽度为 0，区间退化为估计点本身
    members = make_members(REGULAR, prediction,
                           [(12, 12), (12, 12), (12, 12), (12, 12), (12, 12)])
    registry = build(members)
    band = registry.band(ALL_SHIFT)
    assert band.inner == 0.0 and band.outer == 0.0
    policy = Policy.select(12, 'balanced')

    def decide(score):
        live = replace(prediction, key=f'LIVE-{score}', input_values=REGULAR,
                       score=score, outcome=None)
        return recommend(assess_point(live, registry), frozenset(), policy)

    # 下沿恰好达到阈值即进派单（规则：下沿达到才进派单）
    exact = decide(RISK_CUTOFF)
    assessed_exact = assess_point(replace(prediction, key='EXACT', input_values=REGULAR,
                                          score=float(RISK_CUTOFF), outcome=None), registry)
    assert assessed_exact.upper == assessed_exact.lower == RISK_CUTOFF
    assert exact.state == '候选' and exact.reason == 'INTERVAL_ABOVE_TRIGGER'
    # 仅低极小量（浮点真值，而非展示舍入）即转为观察
    hair = decide(RISK_CUTOFF - 1e-9)
    assert hair.state == '观察' and hair.reason == 'BELOW_TRIGGER'
    # 区间跨线（下沿在阈值下、上沿在阈值上）→ 人工
    members_wide = make_members(REGULAR, prediction,
                                [(10, 10), (11, 11), (12, 12), (9, 9), (10, 10), (11, 13)])
    registry_wide = build(members_wide)
    wide_band = registry_wide.band(ALL_SHIFT)
    scale = max(1.0, REGULAR[5] ** 0.5)
    cross_score = RISK_CUTOFF - wide_band.outer * scale / 2
    cross = recommend(assess_point(replace(prediction, key='CROSS', input_values=REGULAR,
                                           score=cross_score, outcome=None), registry_wide),
                      frozenset(), policy)
    assert cross.state == '人工判读' and cross.reason == 'INTERVAL_CROSSES'
