"""시세 항목이 같은 등기 자료를 서로 다르게 해석하지 않도록 한다."""

from datetime import date

from engine.schema import RegistryFacts


def confirmed_debt(facts: RegistryFacts, *, as_of: date) -> int | None:
    """확인한 0원에는 활성 담보가 없고 양수 합계에는 접수일이 있어야 한다."""
    total = facts.senior_debt_total
    if type(total) is not int or total < 0 or (total > 0) != bool(facts.mortgage_dates):
        return None
    if any(received > as_of for received in facts.mortgage_dates):
        return None
    return total
