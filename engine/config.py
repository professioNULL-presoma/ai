"""점수·등급 설정값. 정답셋으로 다시 측정하면서 바꾼다."""

from dataclasses import dataclass, field

from engine.schema import ItemId


@dataclass(frozen=True)
class ScoringConfig:
    good_rate: float = 1.0  # 확인한 항목이 모두 통과해야 확인 양호
    caution_rate: float = 0.7  # 이 비율 이상 통과하면 주의, 미만이면 확인 필요
    min_coverage: float = 0.5  # 점수 대상 중 확인한 비율이 이보다 낮으면 확인 필요
    force_rule: bool = True  # 아래 항목이 미통과면 통과율과 상관없이 확인 필요
    force_ids: frozenset[ItemId] = field(
        default_factory=lambda: frozenset({ItemId.TITLE_RESTRICTION, ItemId.LANDLORD_HUG_LIST})
    )

    def __post_init__(self) -> None:
        if not 0 <= self.caution_rate <= self.good_rate <= 1:
            raise ValueError("0 <= caution_rate <= good_rate <= 1 이어야 합니다")
        if not 0 <= self.min_coverage <= 1:
            raise ValueError("min_coverage는 0과 1 사이여야 합니다")


DEFAULT = ScoringConfig()
