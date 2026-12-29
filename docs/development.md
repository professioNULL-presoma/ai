# 개발 가이드

[← README](../README.md) · [API 명세](api.md)

## 로컬 실행

Python 3.11 (PaddlePaddle이 3.13 이상을 아직 지원하지 않음)

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env        # 필요한 값 채우기 (S3는 s3_key로 받을 때만)

uvicorn app.main:app --reload --port 8000
```

- Swagger: http://localhost:8000/docs
  - `POST /ocr` → **Try it out** → `files`의 **Add string item** → **파일 선택**으로 PDF·사진 고르기 → **Execute**
  - 여러 장이면 **Add string item**을 장 수만큼 누르기. `s3_key`는 비워 두기
- 헬스 체크: `GET /health` → `{"status": "ok"}`
- 첫 OCR 요청 때 PaddleOCR 모델을 내려받고 올리느라 시간이 걸린다. 서버 시작 때 미리 올리려면 `OCR_PRELOAD=true`
- 속도 (M1 CPU, 가상 계약서 2쪽): 모델이 올라간 뒤 약 18초
- 모델: 검출 `PP-OCRv5_mobile_det`, 인식 `korean_PP-OCRv5_mobile_rec`. 모델 이름을 지정하면 PaddleOCR의 `lang` 옵션이 무시되므로 인식 모델을 꼭 한국어로 지정한다

### 가상 계약서로 OCR 확인

```bash
python scripts/make_sample_contract.py      # samples/sample_contract.pdf 생성 (내용 전부 가짜)
curl -F "files=@samples/sample_contract.pdf" http://localhost:8000/ocr
```

### OCR 정확도 평가

```bash
python scripts/eval_ocr.py                                  # samples/ 안의 정답 있는 문서 전부
python scripts/eval_ocr.py --note "det 1600으로 변경"         # 무엇을 바꿨는지 메모와 함께 기록
python scripts/eval_ocr.py --json result.json --gt samples/sample_contract.gt.txt   # Swagger 응답 평가
```

- 정답 파일: 문서와 같은 이름의 `.gt.txt` (예: `sample_contract.pdf` → `sample_contract.gt.txt`). 페이지는 `=====` 줄로 구분
- 지표
  - **CER**: 틀린 글자 수 / 정답 글자 수. **공백 제외 CER**은 띄어쓰기 차이를 뺀 값
  - **숫자 재현율**: 정답의 숫자(금액·날짜·면적)를 그대로 찾은 비율. 계약 요약이 숫자에 달려 있어 따로 본다
- 실행할 때마다 [eval/ocr_history.csv](../eval/ocr_history.csv)에 커밋·모델·설정과 함께 한 줄씩 쌓인다. OCR 설정을 바꾸면 돌려서 같이 커밋한다
- 촬영본으로 평가하려면 가상 계약서를 인쇄해 찍은 사진을 `samples/`에 두고, 같은 이름으로 정답 파일을 복사한다 (실제 계약서 금지)

### 테스트

```bash
pytest
```

테스트는 가짜 OCR 엔진을 써서 PaddleOCR 없이도 돈다.


## 법령·판례 코퍼스

```bash
python scripts/build_legal_corpus.py            # .env의 LAW_OC로 API 호출, 응답은 legal/.cache에 저장 (커밋 안 함)
python scripts/build_legal_corpus.py --offline  # API 중단 시 캐시로 재현. 캐시도 없으면 log.missing에 남김. 조문이나 판례가 0개면 기존 파일을 두고 실패
```

- 수집 목록은 `legal/sources.py`. 판례는 대법원 민사 판례 중 참조조문이 주택임대차보호법·민법 임대차(제618~654조)·공인중개사법인 것만 넣고, 판결 전문(당사자·대리인 이름)은 담지 않는다
- `corpus.json`의 `log`에 API 호출 수, 캐시 사용 수, 오류, 확인 못 한 자료가 남는다
- 연결 (#11, `legal/refs.py`)
  - `/check`: 항목마다 정해 둔 조문(`ITEM_ARTICLES`)과, 그 주제로 모은 판례 중 연결 조문을 인용한 최근 판례 2건. LLM 없음
  - `/review`: 계약서 글자 2개 단위 검색으로 고른 후보 + 주제별 기본 조문을 프롬프트에 주고, LLM은 지적마다 후보 id만 고른다. 후보 밖 id는 서버가 버린다
- 연결 평가: `python eval/run_legal_eval.py` (가상 특약 20문장, `eval/legal_answers.csv`). 연결률·조문 정확도·빈 목록 정답률을 낸다. 실제 LLM을 부른다

## 보증금 확인 엔진 (`engine/`)

공공기관 자료와 집사 비교 기준을 구분해 근거와 함께 보여 준다. 결론("안전하다", "못 돌려받는다")은 쓰지 않는다.

- 공통 형식: `engine/schema.py` (`CheckRequest`, `ItemResult`, `CheckResponse`, `ItemId`)
- 시세 조회와 등기를 연결할 때는 `engine/market/`의 `load_snapshot`, `engine/registry/building.py`의 `run_with_snapshot`, 시세의 `assess` 순으로 실행한다.
- `facts`(`RegistryFacts`)에는 채권최고액 합계, 주택임차권 보증금 합계, 근저당 접수일, 소유권 이전일, 등기부 열람일을 담는다. 임대인 이름은 넣지 않는다
- 계약 상대방, 입금 계좌, 세금 체납, HUG 명단은 사용자가 직접 확인해 `user_checks`로 보낸다
- `passed`는 `status`가 `checked`일 때만 `true`·`false`, `missing`·`unreadable`이면 `null`
- 안내 항목(`priority_repayment`, `balance_day_registry`)은 `checked`여도 `passed`가 `null`이고 점수에서 빠진다
- `evidence`에는 확인한 사실만 쓴다. 결론 표현이 있으면 `ItemResult`를 만들 때 오류가 난다 (`assert_no_verdict`)
- registry는 백엔드가 접근 권한을 확인한 마스킹 PDF의 S3 키를 받는다. market은 계약일 전날까지의 가격과 계약일 기준 등기 사실값을 사용한다. 위반건축물 확인과 가격 계산은 같은 건축물대장 조회 결과를 공유한다.
- [로컬 통합 검증과 미확정 항목](market_integration.md) · [주소](address.md) · [건축물과 가격](public_data.md) · [비율과 한도](ratios.md) · [최우선변제](priority.md)
- 실행 전체는 `engine/check.py`의 `run_check(req)`가 맡는다. registry → market → 사용자 체크 → 점수·등급 순서로 돌고 `CheckResponse`를 돌려준다. eval·테스트에서는 `registry_run`, `market_run`을 넘겨 로컬 자료로 돌릴 수 있다
- 테스트 물건은 모두 가짜 주소와 숫자다. 실제 등기부·이름·주소는 커밋하지 않는다

### 점수·등급 (#10)

- 점수 대상은 안내 항목 2개를 뺀 11개다. `missing`·`unreadable`과 결과에 아예 없는 항목은 분모에서 빼고 `score.missing`에 센다
- 등급 기준은 `engine/config.py`의 `ScoringConfig`에 모여 있다

| 등급 | 조건 |
|---|---|
| 없음(`null`) | 등기부 항목(근저당·권리 제한·최근 이전)을 하나도 확인하지 못함 |
| 확인 양호 | 확인한 항목이 모두 통과 |
| 주의 | 확인한 항목의 70% 이상 통과 |
| 확인 필요 | 70% 미만 통과, 확인한 항목이 점수 대상의 절반 미만(0개 포함), 또는 `title_restriction`·`landlord_hug_list` 미통과(강제 규칙, 끌 수 있음) |

- 안내 문구(`notice`)에는 "11개 중 몇 개를 확인했고 몇 개가 통과했는지"와 다음 행동만 쓴다. 문구도 결론 표현 검사를 거친다

### 평가 (#12)

```bash
python eval/run_eval.py                       # 가상 정답셋 5건 (eval/answers.csv)
python eval/run_eval.py --split 시험           # 개발 / 시험 중 하나만
python eval/run_eval.py --no-record           # 기록 없이 보기만
python eval/run_eval.py --answers eval/private/answers.csv --split 개발   # 로컬 등기 자료, 시세 외부 조회 없음
python eval/run_eval.py --answers eval/private/answers.csv --split 개발 --user-checks all_pass   # 사용자 체크 4개 통과 가정
```

- 정답 파일 한 줄이 매물 하나다: `case_id`, `label`(피해/정상/불확실), `answer_grade`, `answer_source`, `split`, 입력(`fixture` 또는 `address`·`deposit`·`monthly_rent`·`contract_date`·`registry_pdf`), 항목 id별 정답(`true`/`false`/빈칸)
- 지표: 등급 일치율, 피해 재현율(주의 이상), 정상 오경보율, 항목 일치율, 자동 확인 7개 미확인 비율. 재현율·오경보율은 근거 부족 제외 값도 함께 낸다. 분모는 전체 피해·정상 건수 그대로이고 분자에서만 자료 부족으로 확인 필요가 된 경보를 뺀다
- 틀린 결과는 **오판**(근거를 갖고 틀림)과 **근거 부족**(자료가 없어 확인 필요)으로 나눠 센다. 항목도 틀림과 확인 못 함을 나눈다
- 사용자 체크 4개는 평가에서 기본으로 비운다. 평가에는 사용자가 없고, HUG 임대인 사고 이력은 피해 라벨 기준과 겹치기 때문이다
- `--user-checks all_pass`는 4개 모두 기준 통과(true)로 답했다고 가정한다. 비우면 11개 중 4개가 늘 미확인이라 등급 기준(확인 비율 50%)에 닿기 어려워서, 엔진 규칙이 정상·피해를 얼마나 가르는지 따로 보려는 용도다. 피해 사례에도 유리한 가정이므로 피해 재현율은 사용자 체크가 아무것도 잡지 못했을 때의 값으로 읽는다. 시나리오가 다른 실행끼리는 증감을 비교하지 않는다
- 실행마다 정답 파일 옆 `runs/<시각>/`에 `summary.json`(지표, 엔진 버전, 설정, 커밋, 정답 파일 해시)과 `cases.csv`가 남는다. `cases.csv`의 `cause`에 원인(추출 오류 / 기준선 오류 / 누락 항목 / 예외)을 적으면 다음 실행에서 같은 매물에 이어진다
- 가상 예시를 제외한 허가된 표본에만 [시세 조회와 검토 기준](market_integration.md)을 선택할 수 있다. `--live-market`은 주소를 외부 API로 보내므로 대상과 권한을 먼저 확인한다.
- 실제 정답셋(주소·사건번호·등기부)은 `eval/private/`에만 두고 커밋하지 않는다. `eval/runs/`도 커밋하지 않는다
- 시험용은 발표 전 한 번만 잰다. 순서와 기록 방법은 [시험용 최종 측정 절차](final_measurement.md)를 따른다

### 통합 확인 (#42)

`/check`를 HTTP로 불러 1단계(등기부 없음)와 2단계(등기부 포함)를 한 번에 확인하고 응답 규칙을 검사한다.

```bash
python scripts/integration_check.py                    # 로컬: 개발용 피해·정상 각 5건 (S3 대신 eval/private 등기부)
python scripts/integration_check.py --limit 0          # 개발용 전체
python scripts/integration_check.py --require-market   # 마지막 단계에서 점수 대상 시세 항목(안내 제외)이 하나도 확인 안 되면 실패
python scripts/integration_check.py --base-url http://localhost:8000 \
  --address "가상시 가상동 1" --deposit 100000000 --contract-date 2026-12-20 [--s3-key KEY]   # 실행 중인 서버
```

- 검사: 항목 13개, 등급 null 규칙(등기부 항목 확인 여부와 일치), 안내 문구 결론 표현 금지, 1단계 열람일 없음, 로그에 주소 없음, 검사 0건이면 실패
- 2단계에서 열람일을 못 읽은 건 실패가 아니라 `참고`로 따로 보여 준다 (명세상 못 읽으면 null)
- 화면에는 사례 번호와 시세 항목 상태만 찍는다. `--out`으로 응답 전체를 저장할 땐 `eval/private/` 아래에 둔다
- 규칙 위반이 있으면 종료 코드 1

### 등기부 확인 (#18)

레포 루트에서 실행한다. 예시 출력에는 주소와 이름을 포함하지 않는다.

```sh
python -m unittest discover -s tests -p 'test_registry*.py'
PYTHONPATH=. python tests/registry_demo.py
```

- 데모는 가상 요청 5건과 별도로 작성한 갑구·을구 텍스트, 가상 건축물 정보를 사용한다. 정답 파일은 테스트에서만 대조한다. 실제 등기부 정확도 측정은 별도로 수행한다.
- `registry.run(req)`는 요청의 계약일을 포함해 그날까지 접수된 내역을 적용한다. 같은 날의 시간 순서나 법적 우선순위는 판정하지 않는다. 명시된 말소와 변경만 반영하므로 전체 이력이 포함된 자료를 사용한다.
- 최근 이전 기간은 `REGISTRY_RECENT_TRANSFER_DAYS` 또는 `recent_days` 인자로 지정한다. 경계일을 포함한다. 미설정 시 이전일은 facts에 보존하고 기간 비교는 보류한다. 데모의 90일은 테스트용이다.
- 건축HUB 응답을 같은 물건으로 확인한 뒤 `registry.run(req, building=registry.BuildingFacts(violation=False, residential=True))`처럼 전달한다. 미제공은 missing, 값이 불완전하면 unreadable이다. 로컬 통합에서는 확인한 전유부 용도와 위반 표시를 전달한다. 전유공용면적 자료만으로 위반 표시 유무를 알 수 없으면 통과 처리하지 않는다.
- 요청 키는 마스킹과 소유권 검증을 마친 백엔드에서만 받는다. 표제부 누락, 복합 말소 등 판독 불가 시 등기부 항목은 통과시키지 않는다. 취소선만 있는 문서, 스캔본, 주소 일치 여부는 자동 검증하지 않는다.

## 개발 규칙

[harness/CONVENTION.md](https://github.com/professioNULL-presoma/harness/blob/dev/CONVENTION.md)를 따릅니다.

- 기능 브랜치 → `dev` (Squash), 배포 때 `dev` → `main` (Merge commit), PR 승인 1명
- `.env`는 커밋하지 않는다. `.env.example`(값 비운 버전)만 커밋
- 실제 계약서·개인정보는 커밋·이슈·PR에 올리지 않는다. 가상 샘플만 사용
