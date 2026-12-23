"""가상 PDF와 별도 심사 조건을 정식 등기 대조·응답 생성 경로에 연결한다."""

from datetime import date

from engine import market
from engine.check import build_response, registry_for_address
from engine.market.address import resolve
from engine.market.public_data import lookup
from engine.market.ratios import HugInputs, RatioPolicy
from engine.market.whole_house import WholeHouseEvidence
from engine.schema import CheckRequest, CheckResponse, ItemId


def check_document(
    req: CheckRequest, document: dict, *, resolve_address=resolve, query=lookup,
    as_of: date | None = None, policy: RatioPolicy = RatioPolicy(),
    prior_deposits: int | None = None, hug: HugInputs | None = None,
    whole_evidence: WholeHouseEvidence | None = None,
) -> CheckResponse:
    """가상 문서의 채권 상태와 대장 정보를 유지하며 실제 점수 집계를 검증한다."""
    resolution, snapshot = market.load_snapshot(req, resolve_address=resolve_address, query=query, as_of=as_of)
    if not req.registry_s3_key:
        document = {"status": "missing"}
    items, facts, issue = registry_for_address(req, snapshot, document)
    debt_status = next(item.status for item in items if item.id == ItemId.PRIOR_MORTGAGE)

    report = market.assess(
        req, facts, resolution, snapshot, policy=policy, prior_deposits=prior_deposits,
        hug=hug, debt_status=debt_status, whole_evidence=whole_evidence,
    )
    return build_response(req, items, report.items, facts, issue)
