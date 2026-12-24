# 집사 ai

집사 서비스의 AI 서버입니다. FastAPI로 보증금 확인 엔진(`/check`), 계약서 OCR·분석, 법령·판례 근거, 평가를 맡습니다.

## 서비스 개요

| 항목 | 내용 |
|---|---|
| 이름 | 집사 |
| 한 줄 소개 | 부산 대학생·사회초년생이 전세·반전세 계약 전에 '계약이 끝났을 때 보증금을 돌려받을 수 있는지'를 공공 데이터와 공공기관 기준으로 만든 체크리스트로 스스로 확인하게 해 주는 모바일 기준 웹 서비스 |
| 대상 주택 | 부산 다가구·다세대(빌라)·오피스텔. 아파트는 제외 |
| 핵심 기능 | 주소·보증금·계약일·등기부를 넣으면 항목별 통과/미통과/확인 못 함과 근거, 점수와 등급(확인 양호 / 주의 / 확인 필요)을 보여 준다 |
| 보조 기능 | 계약서 OCR로 표준 계약서와 다른 부분·특약 확인, 월세 부가 안내 |
| 연구 목표 | 실제 피해·정상 매물 정답셋으로 기준이 사고를 걸러내는지 측정하고 개선한다 (근거 부족을 뺀 피해 재현율 90%, 등급 일치율 80% 목표) |
| 하지 않는 것 | '안전하다·위험하다' 같은 법률 판단(대법원 2007도1039), 변호사 연결 수수료, 매물 소개·중개. 결과 화면에 법률 자문이 아니라는 안내 표시 |

## 시스템 구조

```
frontend (모바일 웹) ──▶ backend (Spring Boot) ──내부 HTTP──▶ ai (FastAPI, 이 레포)
   민감정보 마스킹            회원·계약서·결과 API             엔진·OCR·분석·평가
                              계약서 status 관리
                                   │
                                   ▼
                              S3 (사진) / DB (URL만)
```

| 구성 | 역할 |
|---|---|
| frontend | 모바일 기준 웹. 민감정보 마스킹은 서버 전송 전 프론트에서 처리 |
| backend | Spring Boot. 회원, 계약서, 분석 결과 조회 API. 계약서 status 관리 |
| ai (이 레포) | FastAPI. 보증금 확인 엔진(`/check`), OCR, 계약서 분석, 법령·판례 근거, 평가 |

- **연동**: backend → ai 내부 HTTP 호출. 진행 상황은 계약서 status(분석 중 / 완료 / 실패)로 관리
- **저장**: 사진은 S3, DB에는 URL만. 주민번호는 저장하지 않고 원본 사진은 분석 후 삭제
- **배포**: EC2 수동 배포 먼저, CI/CD는 이후

### 사용자 흐름

- 보증금 확인 (핵심): 로그인 → 주소·보증금·계약일 입력 → 등기부 PDF 업로드 → 사용자 체크 4개 → 결과(점수·등급, 항목별 근거, 다음 행동, 상담기관 안내)
- 계약서 확인 (보조): 계약서 촬영 → 분석 중 → 표준 계약서와 다른 부분·특약 확인할 점 → 집주인에게 물어볼 질문

## 이 레포가 맡는 기능

### 1. 보증금 확인 엔진 (`engine/`, 핵심)
- 등기부·공공 데이터·사용자 체크로 항목 11개를 판정하고 점수·등급을 낸다 (아래 [보증금 확인 엔진](#보증금-확인-엔진-engine))
- 항목별 근거 문장, 기준선, 출처, 관련 판례

### 2. 평가 (연구 핵심)
- 실제 피해 매물·정상 매물 정답셋으로 등급 일치율, 피해 재현율, 정상 오경보율, 항목 일치율, 미확인 비율을 잰다 (`eval/run_eval.py`)
- 기준·코드를 바꿀 때마다 다시 재고 기록한다

### 3. 계약서 OCR·분석 (보조)
- 계약서 사진·PDF에서 텍스트 추출, 조항 단위 분리, 원문 위치 유지 (`/ocr`)
- 계약 조건 추출 (`/extract`), 특약 확인할 점 찾기 (`/review`)

### 4. 법령·판례 근거
- 항목 id → 법령 조문·판례를 국가법령정보 Open API로 불러와 연결
- 공식 출처에서 확인한 자료만 `legal/corpus.json`에 담는다 (#9). 확인 못 한 자료·시행 전 조문은 연결하지 않는다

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

## 일정

| 날짜 | 마일스톤 |
|---|---|
| 12/23 | 엔진 모듈 연결, backend·화면 연동 |
| 12/24~25 | 통합 테스트, 지표 측정 |
| 12/26 | 기능 동결 |
| 12/28 | 최종 발표 |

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
- 실행할 때마다 [eval/ocr_history.csv](eval/ocr_history.csv)에 커밋·모델·설정과 함께 한 줄씩 쌓인다. OCR 설정을 바꾸면 돌려서 같이 커밋한다
- 촬영본으로 평가하려면 가상 계약서를 인쇄해 찍은 사진을 `samples/`에 두고, 같은 이름으로 정답 파일을 복사한다 (실제 계약서 금지)

### 테스트

```bash
pytest
```

테스트는 가짜 OCR 엔진을 써서 PaddleOCR 없이도 돈다.

## API

### `POST /ocr` 계약서 글자 읽기

`multipart/form-data`로 `files`(여러 개 가능)와 `s3_key` 중 **하나만** 보낸다.

| 필드 | 타입 | 설명 |
|---|---|---|
| files | File[] | 계약서 PDF·JPG·PNG. 페이지 번호는 업로드 순서대로 이어진다 |
| s3_key | string | backend가 S3에 올린 파일의 키 |

**Response** `200`

```json
{
  "page_count": 2,
  "pages": [
    {
      "page": 1,
      "width": 1654,
      "height": 2339,
      "text": "부동산(주택) 월세 계약서\n임대인과 임차인 쌍방은 ...",
      "lines": [
        { "text": "부동산(주택) 월세 계약서", "confidence": 0.998, "bbox": [166, 158, 666, 222] }
      ],
      "avg_confidence": 0.97,
      "needs_retake": false
    }
  ],
  "retake_pages": []
}
```

- `bbox`: `[x1, y1, x2, y2]`, 페이지 이미지 픽셀 좌표 (좌상단 기준). PDF는 `PDF_DPI`로 렌더링한 크기 기준
- `needs_retake`: 읽은 줄이 `OCR_MIN_LINES`보다 적거나 평균 신뢰도가 `OCR_MIN_CONFIDENCE`보다 낮은 페이지. `retake_pages`에 모아서 준다

| 코드 | 언제 |
|---|---|
| 400 | `files`·`s3_key`를 둘 다 보내거나 둘 다 안 보냄, 페이지 수 초과, 깨진 파일 |
| 413 | 파일 용량 초과 (`MAX_UPLOAD_MB`) |
| 415 | 지원하지 않는 형식 |
| 502 | S3에서 파일을 받지 못함 |

업로드된 파일은 디스크에 저장하지 않고 메모리에서만 처리한다.

### 분석 공통 (`/extract`, `/review`)

- LLM: Claude `claude-opus-5-5` (`.env`의 `CLAUDE_MODEL`, 생각 깊이는 `LLM_EFFORT`, 기본 `medium`). 예전 `LLM_MODEL`은 읽지 않으니 지워도 된다. `CLAUDE_MODEL`이 `claude-`로 시작하지 않으면 서버가 시작되지 않는다. 안전 분류기가 거절하면 서버가 다른 모델로 한 번 더 시도한다
- 입력 `pages`: `/ocr` 응답의 `pages`를 그대로 넣는다. `lines`·`width`·`height`가 있으면 원문 근거에 위치(`bbox`, 0~1 비율)가 붙고, `text`만 있어도 동작한다
- **원문 근거 검증**: LLM이 인용한 문장을 OCR 결과에서 다시 찾아 실제 원문·페이지·위치로 바꾼다. 원문에서 찾지 못한 인용은 버린다
- 응답 `meta`의 `model_name`, `model_version`, `prompt_version`은 `/review` 결과와 함께 DB에 저장한다 (프롬프트를 바꾸면 버전을 올림). `/extract`는 `meta.extraction_version`만 저장하고 모델명·버전은 저장하지 않는다
- **오류**: 시간 초과 `504`, 그 밖의 LLM 호출 실패·인증 정보 없음·응답 형식 오류 `502` (`detail`에 사유, 응답 원문은 넣지 않음). 계약서 내용은 로그에 남기지 않고 토큰 수·시간만 남긴다
- **제한 시간·재시도**: 단계별 제한 시간 `/extract` 90초, `/review` 180초 (`LLM_EXTRACT_TIMEOUT_SEC`, `LLM_REVIEW_TIMEOUT_SEC`). ai는 재시도하지 않고(`LLM_MAX_RETRIES=0`) backend가 재시도를 맡는다
- **근거 찾는 순서**: 모든 페이지에서 정확히 일치하는 문장을 먼저 찾되, 숫자 중간에서 시작하거나 끝나는 일치는 버린다. 없으면 비슷한 한 줄을 쓰는데, 인용문의 숫자와 단위(만·천·원·년·월·일 등)가 그 줄에 모두 있을 때만 인정 (예: "5만원" 인용에 "15만원"·"5천원" 줄은 안 붙음)
- **뜻이 다른 문장은 근거가 아님**: 숫자 사이의 점은 지우지 않아 "1.5만원"≠"15만원", "2027.1.12"≠"2027.11.2". 정확히 일치해도 바로 뒤에 부정("하지 않는다", "수 없다")이 이어지면 버리고, 비슷한 줄은 부정 표현(않·없·못·아니·불가)과 당사자(임차인·임대인 등)가 같아야 인정. 띄어쓰기·천 단위 쉼표만 다른 인용은 그대로 인정

### `POST /extract` 계약 조건 정리

`application/json`: `{ "pages": [...] }`

응답 필드는 ERD `contract_details` 컬럼과 같다. 판독하지 못한 항목은 `null`, 금액은 원 단위, 날짜는 `YYYY-MM-DD`.

**값과 근거 일치 확인**: 금액(`deposit_amount`, `monthly_rent_amount`, `maintenance_fee_amount`, `deposit_schedule[].amount`), 날짜(`*_date`, `deposit_schedule[].due_date`), 지급일(`rent_payment_day`)은 같은 항목의 원문 근거에 그 값이 실제로 적혀 있을 때만 돌려주고, 확인할 수 없으면 `null`이다 (예: 원문 "월세 5만원"인데 LLM이 500000을 내면 `null`). 한글 금액("오백만원정"), 만·억 단위, 쉼표, 여러 날짜 표기를 읽는다. 값을 뒷받침하지 못한 근거는 `evidence`에서 빠진다. "인도일로부터"로 적힌 시작일은 인도일 근거로 확인한다.

```json
{
  "lease_type": "MONTHLY_RENT",
  "contract_kind": null,
  "property_type": "ONE_ROOM",
  "property_address_masked": "부산광역시 금정구 가상로 123,101동 202호",
  "deposit_amount": 5000000,
  "deposit_schedule": [],
  "monthly_rent_amount": 450000,
  "rent_payment_day": 25,
  "maintenance_fee_amount": 50000,
  "maintenance_fee_details": {
    "included_items": [],
    "excluded_items": [],
    "calculation": "정액",
    "note": "포함 항목:별도 협의"
  },
  "contract_signed_date": "2026-12-01",
  "handover_date": "2027-01-01",
  "lease_start_date": "2027-01-01",
  "lease_end_date": "2028-12-31",
  "special_terms": [
    {
      "label": "특약 2항",
      "text": "2.퇴실 시 청소비 15만원은 보증금에서 공제한다",
      "evidence": {
        "page": 2,
        "clause_label": "특약 2항",
        "text": "2.퇴실 시 청소비 15만원은 보증금에서 공제한다",
        "bbox": [0.099, 0.202, 0.448, 0.213]
      }
    }
  ],
  "evidence": [
    {
      "field": "deposit_amount",
      "page": 1,
      "clause_label": "제1조",
      "text": "제1조(보증금과 차임)보증금 금 오백만원정(W5,000,000)",
      "bbox": [0.097, 0.296, 0.537, 0.312]
    },
    {
      "field": "lease_end_date",
      "page": 1,
      "clause_label": "제2조",
      "text": "임대차 기간은 인도일로부터 2028년 12월 31일까지(24개월)로 한다.",
      "bbox": [0.102, 0.415, 0.592, 0.428]
    }
  ],
  "meta": {
    "model_name": "claude-opus-5-5",
    "model_version": "claude-opus-5-5",
    "prompt_version": 2,
    "extraction_version": 2
  }
}
```

모든 키는 항상 들어 있다 (값이 없으면 `null`·`[]`). `special_terms`에는 OCR 원문에서 확인된 특약만 담기므로 `evidence`가 항상 있다. 이 응답을 그대로 `/review`의 `contract`에 넣는다 (키를 빼면 `422`).

코드값: `lease_type` MONTHLY_RENT / JEONSE / OTHER, `contract_kind` NEW / RENEWAL / OTHER, `property_type` ONE_ROOM / OFFICETEL / APARTMENT / VILLA / HOUSE / OTHER, `deposit_schedule[].kind` CONTRACT / INTERIM / BALANCE / OTHER

가상 계약서 2쪽 기준 약 17초.

### `POST /review` 확인할 점 찾기

`application/json`: `{ "pages": [...], "contract": {/extract 응답, 선택} }`

응답 형식은 [harness/docs/findings.md](https://github.com/professioNULL-presoma/harness/blob/dev/docs/findings.md)를 따른다.

```json
{
  "summary": "보증금 500만 원, 월세 45만 원, 관리비 5만 원, 계약 기간 2027년 1월 1일~2028년 12월 31일인 계약이에요. 주의할 점 2개, 확인할 점 10개를 찾았어요. 특히 보증금 공제, 중도 퇴실 조건은 계약 전에 꼭 확인해 보세요. 계약서에 빠진 내용 5개도 집주인과 정해 두면 좋아요.",
  "counts": { "CAUTION": 2, "CHECK": 10, "GOOD": 3 },
  "findings": [
    {
      "id": "f1",
      "category": "MUST_KNOW",
      "risk_level": "CAUTION",
      "topic": "EARLY_TERMINATION",
      "title": "중도 퇴실하면 새 임차인과 중개수수료를 부담해야 해요",
      "explanation": "…",
      "actions": ["중도 퇴실 시 몇 개월 전에 알려야 하는지 정해 보세요."],
      "evidence": [{ "page": 2, "clause_label": "특약 3항", "text": "3.계약기간 내 중도 퇴실 시 …", "bbox": [0.098, 0.23, 0.682, 0.244] }],
      "question": "중도 퇴실이 필요할 때 새 임차인을 못 구하면 월세와 중개수수료는 어떻게 처리되나요?",
      "law_refs": []
    }
  ],
  "meta": { "model_name": "claude-opus-5-5", "model_version": "claude-opus-5-5", "prompt_version": 4 }
}
```

- `findings`는 위험도 순(CAUTION → CHECK → GOOD). `GOOD`은 `question`이 `null`, `actions`가 `[]`
- 원문에서 확인된 근거가 없는 항목은 `MISSING`(빠진 내용)만 남기고 나머지는 뺀다
- `CAUTION`·`CHECK`는 `question`이 항상 비어 있지 않다. LLM이 비워 두면 주제에 맞는 기본 질문을 넣는다 (응답 모델에서도 검증)
- `summary`는 LLM이 쓰지 않고 서버가 만든다. 검증된 계약 조건(`contract`, 즉 /extract 응답의 null 아닌 금액·기간)과 최종 `findings`의 개수·주의 주제만 쓴다. 그래서 findings에서 빠진 주장(예: 근거 없는 "월세 50만 원")은 요약에도 나오지 않는다. `contract`를 안 넣으면 조건 문장 없이 findings만으로 만든다
- `law_refs`는 법령 RAG(4주차) 전까지 `[]`
- 가상 계약서 2쪽 기준 약 55~70초. `/ocr` → `/extract` → `/review` 합치면 1분 30초 정도라 backend는 비동기로 호출해야 한다

### `POST /check` 보증금 확인

`application/json`: `{ "address", "deposit", "monthly_rent", "contract_date", "registry_s3_key", "other_deposits", "user_checks" }`. 필드와 응답 형식은 [harness/docs/check.md](https://github.com/professioNULL-presoma/harness/blob/dev/docs/check.md)를 따른다.

- 응답은 항목 13개(`items`), 점수(`score`), 등급(`grade`: 확인 양호·주의·확인 필요), 안내 문구(`notice`), 등기부 열람일(`registry_viewed_on`)이다
- **두 단계 결과**: 등기부 항목을 하나도 확인하지 못하면(미제출·판독 실패) `grade`는 `null`이고 "몇 개 중 몇 개 통과"만 준다. 등기부를 넣으면 등급까지 나온다
- `other_deposits`에는 내 보증금을 뺀 다른 임차인 보증금 합계(원)를 입력한다. 등기된 보증금을 포함한다. 모르면 `null`, 없음을 확인했으면 `0`을 보낸다.
- 집사 비교 상한은 전세가율 70%, 선순위 합산 비율 126%다. 별도로 확인된 선순위 합계가 없으면 사용자 입력을 합산에 한 번 반영하고 실제 선순위 여부는 별도로 확인하도록 안내한다.
- 등기부 열람일이 계약일보다 30일 넘게 앞서면 `notice`에 최신 등기부로 다시 확인하라는 안내가 붙는다
- 등기부를 못 받았거나 외부 자료 조회가 실패한 항목은 오류가 아니라 `200` + `missing`으로 응답한다
- 입력 오류는 `422`, 처리 중 예외는 `500`이다. 500 응답과 로그에는 예외 종류만 남기고 메시지(등기부 원문이 섞일 수 있음)는 남기지 않는다
- 로그에는 처리 시간, 등급, 점수만 남긴다. 주소와 S3 키는 남기지 않는다
- `registry_s3_key`는 backend가 소유권을 확인한 마스킹 PDF 키만 넣는다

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
- [로컬 통합 검증과 미확정 항목](docs/market_integration.md) · [주소](docs/address.md) · [건축물과 가격](docs/public_data.md) · [비율과 한도](docs/ratios.md) · [최우선변제](docs/priority.md)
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
- 가상 예시를 제외한 허가된 표본에만 [시세 조회와 검토 기준](docs/market_integration.md)을 선택할 수 있다. `--live-market`은 주소를 외부 API로 보내므로 대상과 권한을 먼저 확인한다.
- 실제 정답셋(주소·사건번호·등기부)은 `eval/private/`에만 두고 커밋하지 않는다. `eval/runs/`도 커밋하지 않는다
- 시험용은 발표 전 한 번만 잰다. 순서와 기록 방법은 [시험용 최종 측정 절차](docs/final_measurement.md)를 따른다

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
