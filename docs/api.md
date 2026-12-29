# API 명세

[← README](../README.md)

## `POST /ocr` 계약서 글자 읽기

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

## 분석 공통 (`/extract`, `/review`)

- LLM: Claude `claude-opus-5-5` (`.env`의 `CLAUDE_MODEL`, 생각 깊이는 `LLM_EFFORT`, 기본 `medium`). 예전 `LLM_MODEL`은 읽지 않으니 지워도 된다. `CLAUDE_MODEL`이 `claude-`로 시작하지 않으면 서버가 시작되지 않는다. 안전 분류기가 거절하면 서버가 다른 모델로 한 번 더 시도한다
- 입력 `pages`: `/ocr` 응답의 `pages`를 그대로 넣는다. `lines`·`width`·`height`가 있으면 원문 근거에 위치(`bbox`, 0~1 비율)가 붙고, `text`만 있어도 동작한다
- **원문 근거 검증**: LLM이 인용한 문장을 OCR 결과에서 다시 찾아 실제 원문·페이지·위치로 바꾼다. 원문에서 찾지 못한 인용은 버린다
- 응답 `meta`의 `model_name`, `model_version`, `prompt_version`은 `/review` 결과와 함께 DB에 저장한다 (프롬프트를 바꾸면 버전을 올림). `/extract`는 `meta.extraction_version`만 저장하고 모델명·버전은 저장하지 않는다
- **오류**: 시간 초과 `504`, 그 밖의 LLM 호출 실패·인증 정보 없음·응답 형식 오류 `502` (`detail`에 사유, 응답 원문은 넣지 않음). 계약서 내용은 로그에 남기지 않고 토큰 수·시간만 남긴다
- **제한 시간·재시도**: 단계별 제한 시간 `/extract` 90초, `/review` 180초 (`LLM_EXTRACT_TIMEOUT_SEC`, `LLM_REVIEW_TIMEOUT_SEC`). ai는 재시도하지 않고(`LLM_MAX_RETRIES=0`) backend가 재시도를 맡는다
- **근거 찾는 순서**: 모든 페이지에서 정확히 일치하는 문장을 먼저 찾되, 숫자 중간에서 시작하거나 끝나는 일치는 버린다. 없으면 비슷한 한 줄을 쓰는데, 인용문의 숫자와 단위(만·천·원·년·월·일 등)가 그 줄에 모두 있을 때만 인정 (예: "5만원" 인용에 "15만원"·"5천원" 줄은 안 붙음)
- **뜻이 다른 문장은 근거가 아님**: 숫자 사이의 점은 지우지 않아 "1.5만원"≠"15만원", "2027.1.12"≠"2027.11.2". 정확히 일치해도 바로 뒤에 부정("하지 않는다", "수 없다")이 이어지면 버리고, 비슷한 줄은 부정 표현(않·없·못·아니·불가)과 당사자(임차인·임대인 등)가 같아야 인정. 띄어쓰기·천 단위 쉼표만 다른 인용은 그대로 인정

## `POST /extract` 계약 조건 정리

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

## `POST /review` 확인할 점 찾기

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

## `POST /check` 보증금 확인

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

