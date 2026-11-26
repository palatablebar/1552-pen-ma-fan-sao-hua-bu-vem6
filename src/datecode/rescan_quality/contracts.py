from dataclasses import dataclass
from ..defect_stumps.contracts import Prediction

RISK_MODE = False

# 与回放分组切片共用的工况阈值：带速 150 m/min、反光 48%
SPEED_LIMIT = 150.0
GLARE_LIMIT = 48.0

# 各层区间至少需要的成熟实绩条数
MIN_STRATUM_SIZE = 3

# 独立覆盖核验所需的最小实绩数（须能折成互不重叠的拟合折与核验折）
MIN_INDEPENDENT_CHECK = 6

# 组合实绩缩窄前必须达到的最低实测覆盖（双侧落入率）
COMBINED_COVERAGE_TARGET = 0.8


@dataclass(frozen=True, slots=True)
class Verification:
    method: str
    parameters: tuple
    size: int
    positives: int | None

    def __post_init__(self):
        if self.size < 0 or self.positives is not None and not 0 <= self.positives <= self.size:
            raise ValueError('校准回查计数失衡')


@dataclass(frozen=True, slots=True)
class StratumBand:
    """单个工况层的校准区间（误差为物理尺度上的非负双侧量）。"""

    stratum: str
    inner: float
    outer: float
    size: int
    coverage: float | None
    eligible: bool
    note: str

    def evidence(self):
        return {'区间来源': self.stratum, '校准实绩': self.size, '实测覆盖率': self.coverage,
                '可用': self.eligible, '说明': self.note}


@dataclass(frozen=True, slots=True)
class IntervalRegistry:
    """分条件校准区间库，只允许由校准窗内成熟实绩拟合。"""

    coverage: float
    bands: tuple[StratumBand, ...]
    catalogue: dict

    def band(self, stratum):
        return self.catalogue.get(stratum)

    def evidence(self):
        return [band.evidence() for band in self.bands]


@dataclass(frozen=True, slots=True)
class IntervalSelection:
    """单据选用区间的来源与回退依据。"""

    source: str
    band: StratumBand | None
    eligible: bool
    reason: str
    chain: tuple[str, ...]
    conditions: tuple[str, ...]

    def evidence(self):
        return {'区间来源': self.source, '选用原因': self.reason, '回退顺序': ' → '.join(self.chain),
                '命中工况': '、'.join(self.conditions) or '常规工况',
                '校准实绩': None if self.band is None else self.band.size,
                '实测覆盖率': None if self.band is None else self.band.coverage}


@dataclass(frozen=True, slots=True)
class Assessment:
    raw: Prediction
    estimate: float
    lower: float | None
    upper: float | None
    uncertain: bool
    interval: IntervalSelection | None = None


@dataclass(frozen=True, slots=True)
class CalibrationRow:
    index: int
    predicted: float | None
    observed: float | None
    count: int


@dataclass(frozen=True, slots=True)
class ModelReport:
    status: str
    count: int
    mae: float | None
    error: float | None
    buckets: tuple[CalibrationRow, ...]
    auxiliary: int | float | None
