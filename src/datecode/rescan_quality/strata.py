"""分条件预测区间：仅由校准窗内已成熟实绩拟合，按工况选带。

层级与回退顺序（规则见 docs/SPEC.md「分条件预测区间」）：

* 高速且多反光：先取组合层 ``speed_glare``，只有组合实绩的实测覆盖率达到
  覆盖目标时才允许缩窄；否则区间必须兜回 ``all_shift`` 全班带。
* 仅高速：``speed`` 层不可用时回退 ``all_shift``。
* 仅多反光：``glare`` 层不可用时回退 ``all_shift``。
* 常规工况：始终使用 ``all_shift``。

回放标签不进入本模块——拟合输入由调用方限定为校准窗单据。
"""

from .contracts import (COMBINED_COVERAGE_TARGET, MIN_INDEPENDENT_CHECK,
                        MIN_STRATUM_SIZE, IntervalRegistry,
                        IntervalSelection, StratumBand, SPEED_LIMIT, GLARE_LIMIT)

ALL_SHIFT = 'all_shift'
SPEED = 'speed'
GLARE = 'glare'
SPEED_GLARE = 'speed_glare'

STRATUM_LABELS = {
    ALL_SHIFT: '全班校准区间',
    SPEED: '高速工况区间',
    GLARE: '多反光工况区间',
    SPEED_GLARE: '高速×多反光组合区间',
}

# 选带优先级；组合工况把全班带放在兜底层
FALLBACK_CHAINS = {
    'regular': (ALL_SHIFT,),
    SPEED: (SPEED, ALL_SHIFT),
    GLARE: (GLARE, ALL_SHIFT),
    SPEED_GLARE: (SPEED_GLARE, SPEED, GLARE, ALL_SHIFT),
}


def operating_conditions(raw):
    """返回单据命中的工况标签。缺测字段不参与判定。"""

    speed, _head_gap, _ink_age, _tension, specular, _frames = raw.input_values
    missing = frozenset(raw.missing)
    conditions = []
    if 'speed' not in missing and speed >= SPEED_LIMIT:
        conditions.append(SPEED)
    if 'specular' not in missing and specular >= GLARE_LIMIT:
        conditions.append(GLARE)
    return tuple(conditions)


def condition_key(conditions):
    if SPEED in conditions and GLARE in conditions:
        return SPEED_GLARE
    if SPEED in conditions:
        return SPEED
    if GLARE in conditions:
        return GLARE
    return 'regular'


def stratum_membership(raw):
    """一条校准实绩可以同时归属多个层（组合层与单工况层、全班层）。"""

    layers = [ALL_SHIFT]
    conditions = operating_conditions(raw)
    layers.extend(conditions)
    if SPEED in conditions and GLARE in conditions:
        layers.append(SPEED_GLARE)
    return tuple(layers)


def _within(reading, lower, upper):
    return lower <= reading <= upper


def _split_fold(members):
    """按单号稳定折半，保证拟合折与核验折互不重叠（覆盖估计无泄漏）。"""

    ordered = sorted(members, key=lambda point: point.key)
    middle = len(ordered) // 2
    return ordered[:middle], ordered[middle:]


def _quantiles(points, scale_of, ranked_error, coverage_target):
    expected = []
    potential = []
    for point in points:
        scale = scale_of(point)
        divergence = (point.score - point.outcome) / scale
        expected.append(max(0.0, divergence))
        potential.append(max(0.0, -divergence))
    inner = ranked_error(expected, max(coverage_target, .85))
    outer = ranked_error(potential, max(coverage_target, .88))
    return inner, outer


def _cross_fitted_coverage(members, scale_of, ranked_error, coverage_target):
    """交叉拟合：分位带在一折拟合、另一折核验，返回独立覆盖率。

    实际下发的带仍在全层样本上拟合（见 ``fit_band``），这里仅用互不重叠的
    核验折估计覆盖率，避免拿参与拟合的样本自证覆盖。
    """

    fit_fold, check_fold = _split_fold(members)
    inner, outer = _quantiles(fit_fold, scale_of, ranked_error, coverage_target)
    covered = 0
    for point in check_fold:
        scale = scale_of(point)
        lower = max(0.0, point.score - inner * scale)
        upper = point.score + outer * scale
        covered += _within(point.outcome, lower, upper)
    return covered / len(check_fold)


def fit_band(stratum, members, scale_of, ranked_error, coverage_target):
    """拟合单层双侧误差带。

    组合层（高速×多反光）必须通过独立覆盖率核验才允许缩窄；其余层沿用
    保序分位带（对校准样本保守），独立覆盖率仅作证据展示、不作淘汰。
    """

    size = len(members)
    if size < MIN_STRATUM_SIZE:
        return StratumBand(stratum, 0.0, 0.0, size, None, False,
                           f'成熟实绩 {size} 条，少于 {MIN_STRATUM_SIZE} 条，区间不可用')
    inner, outer = _quantiles(members, scale_of, ranked_error, coverage_target)
    if size < MIN_INDEPENDENT_CHECK:
        observed_coverage = None
        coverage_note = '实绩不足以独立核验覆盖率'
    else:
        observed_coverage = round(
            _cross_fitted_coverage(members, scale_of, ranked_error, coverage_target), 4)
        coverage_note = f'独立覆盖率 {observed_coverage:.2f}'
    if stratum == SPEED_GLARE:
        eligible = observed_coverage is not None and observed_coverage >= COMBINED_COVERAGE_TARGET
        note = ('组合实绩覆盖率达标，允许缩窄' if eligible
                else f'{coverage_note}，未达 {COMBINED_COVERAGE_TARGET:.2f}，回退全班带兜底')
    else:
        eligible = True
        note = f'校准窗成熟实绩拟合，{coverage_note}'
    return StratumBand(stratum, inner, outer, size, observed_coverage, eligible, note)


def fit_registry(calibration_points, scale_of, ranked_error, coverage):
    """拟合完整区间库。输入必须已经限定为校准窗成熟实绩。"""

    buckets = {ALL_SHIFT: [], SPEED: [], GLARE: [], SPEED_GLARE: []}
    for point in calibration_points:
        if not point.observed or point.outcome is None:
            continue
        for layer in stratum_membership(point):
            buckets[layer].append(point)
    ordered = (ALL_SHIFT, SPEED, GLARE, SPEED_GLARE)
    bands = tuple(fit_band(name, buckets[name], scale_of, ranked_error, coverage) for name in ordered)
    catalogue = {band.stratum: band for band in bands}
    return IntervalRegistry(coverage, bands, catalogue)


def select_interval(raw, registry):
    """按单据工况选择区间，缺工况实测或无有效区间时显式判为不可用。"""

    conditions = operating_conditions(raw)
    missing = frozenset(raw.missing)
    if 'speed' in missing or 'specular' in missing:
        absent = '、'.join(name for name in ('speed', 'specular') if name in missing)
        return IntervalSelection('unavailable', None, False, f'缺工况实测（{absent}），转人工判读',
                                 (), conditions)
    key = condition_key(conditions)
    chain = FALLBACK_CHAINS[key]
    # 组合工况：组合带未达覆盖目标时不得用于缩窄，直接兜回全班带
    if key == SPEED_GLARE:
        combined = registry.band(SPEED_GLARE)
        if combined is not None and combined.eligible:
            return IntervalSelection(SPEED_GLARE, combined, True, combined.note, chain, conditions)
        all_band = registry.band(ALL_SHIFT)
        if all_band is None or not all_band.eligible:
            return IntervalSelection('unavailable', None, False, '无有效区间，转人工判读', chain, conditions)
        reason = combined.note if combined is not None else '组合层实绩不足，回退全班带兜底'
        return IntervalSelection(ALL_SHIFT, all_band, True, reason, chain, conditions)
    for stratum in chain:
        band = registry.band(stratum)
        if band is not None and band.eligible:
            reason = '校准窗成熟实绩拟合' if stratum != ALL_SHIFT else '工况层实绩不足，回退全班带兜底'
            if stratum == ALL_SHIFT and key == 'regular':
                reason = '常规工况使用全班校准区间'
            return IntervalSelection(stratum, band, True, reason, chain, conditions)
    return IntervalSelection('unavailable', None, False, '无有效区间，转人工判读', chain, conditions)
