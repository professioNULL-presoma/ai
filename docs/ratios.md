# 시세와 보증 금액 비교

`engine.market.ratios.calculate(req, facts, ...)`는 전세가율, 반환보증 금액 비교, 선순위 합산 비율을 이 순서로 반환한다. #23의 `CheckRequest`, `RegistryFacts`, `ItemResult`를 그대로 사용한다. 모든 금액은 원 단위이며 비율 1은 100%다.

| 항목 | value | threshold | 적용 조건 |
|---|---|---|---|
| `jeonse_ratio` | 내 보증금 ÷ 매매 시세 | `RatioPolicy.jeonse_limit` | 매매 시세와 출처가 있어야 한다. 월세 계약은 보증금만 반영했다고 표시한다. |
| `guarantee_insurance` | 내 보증금 | 신규 반환보증의 금액 조건을 비교하기 위한 한도 | 적용 주택가격과 출처, 지역, 선순위 내역을 별도로 확인해야 한다. 월세가 있으면 적용 전환율도 필요하다. |
| `senior_debt_ratio` | (근저당 채권최고액 합계 + 선순위 보증금 + 내 보증금) ÷ 공시가격 | `RatioPolicy.senior_limit` | 집사 내부 지표다. 두 선순위 금액과 공시가격, 출처가 모두 필요하다. |

두 비율의 기본 기준값은 `None`이다. 수치에 합의하기 전까지 계산 가능한 비율은 `value`에만 남기고 `status=missing`, `passed=null`로 점수에서 뺀다. 테스트에서 지정한 임계값은 예시다. 비교할 때는 반올림 전 수치를 사용한다.

채권액이 0원인데 활성 담보 접수일이 있거나 양수인데 접수일이 비어 있으면 `confirmed_debt`에서 보류한다. 이런 경우 보증 금액과 선순위 비율을 평가하지 않는다. 매매 시세를 별도로 확인한 전세가율은 계산할 수 있다.

## 입력 원칙

- #14의 `market_price`, `market_source`, `market_status`를 각각 `sale_price`, `sale_source`, `sale_status`로 전달한다. 공시가격은 `public_price`, `public_source`, `public_status`를 사용한다. 출처에는 기관과 가격 기준일을 포함한다.
- `facts.senior_debt_total`은 등기부에 남아 있는 근저당 채권최고액 합계다. 따로 판독 상태를 알면 `debt_status`로 넘긴다. 판독 실패는 `unreadable`, 조회 실패·자료 부재는 `missing`이다.
- `prior_deposits`는 별도로 확인한 다른 임차인의 선순위 보증금 합계다. 등기부에 근저당이 없다는 이유만으로 이 값을 0으로 설정하지 않는다. 두 항목 모두 확인한 0원과 미확인 값인 `None`을 구분한다.

## 신규 반환보증의 금액 조건

[HUG 상품개요와 주택가격 산정기준](https://www.khug.or.kr/hug/web/ig/dr/igdr000001.jsp?tabMenu=Y)에 따라 신청일과 주택 유형에 맞는 적용 주택가격을 `HugInputs.house_price`로 전달한다. 공시가격을 일괄 적용하지 않는다. 예를 들어 아파트·오피스텔은 시세 우선순위가 있고, 오피스텔은 국세청 기준시가를 확인해야 한다. 등기부 합계가 공제할 선순위 담보채권과 일치하는지 확인한 경우에만 `debt_confirmed=True`로 설정한다.

1. 적용 주택가격의 90%에서 선순위 담보채권과 선순위 보증금을 차감한다.
2. 수도권 7억 원, 그 외 5억 원의 지역 상한을 적용한다. 월세가 있으면 이 상한에서 `월세 × 12 ÷ 연 전월세전환율`을 뺀다. [HUG 전환율 안내](https://www.khug.or.kr/hug/web/cs/no/csno000002.jsp?articleId=37801&mode=S)에 따라 신청 시점에 맞는 비율을 `rent_conversion_rate`로 지정한다. 계약일로 추정하지 않는다.
3. 두 금액 중 작은 값의 원 미만을 버리고 하한을 0원으로 둔다. 그 금액까지 내 보증금이 들어오는지만 확인한다.

가상 다세대주택의 공시가격 1억 원에 140%를 적용하면 주택가격은 1억 4천만 원이다. 차감 전 90%는 1억 2,600만 원이다. 선순위 담보채권이 3천만 원이고 다른 선순위 보증금이 0원으로 확인되면 차감 후에는 9,600만 원이 남는다. 보증금 1억 원은 단순 가격 비교를 통과해도 차감 후 한도는 초과한다.

이 결과로 가입 여부를 판단하지 않는다. 선순위채권 별도 비율 조건, 다가구 등의 추가 조건, 권리침해 여부, 계약 요건, 갱신 특례는 여기서 심사하지 않는다. 전세가율의 분자와 분모는 [한국부동산원 가격비율 설명](https://www.reb.or.kr/reb/cm/cntnts/cntntsView.do?cntntsId=1055&mi=10336&statId=S235920285)을 참고했다.

## 검증

저장소 루트에서 가상 금액으로 한도 경계, 월세 환산, 미확인·판독 실패와 자료 출처를 검증한다.

```sh
python -m pytest -q tests/test_ratios.py tests/test_schema.py
```
