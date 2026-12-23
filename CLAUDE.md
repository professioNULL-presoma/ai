# CLAUDE.md

집사 서비스의 ai 레포 (FastAPI). 서비스 개요와 기능 범위는 [README.md](README.md)를 본다.

- **메인: 전세·반전세 보증금 확인 엔진** (`engine/`, `POST /check`). 주소·보증금·계약일·등기부로 공공기관 기준 항목을 확인하고 항목별 근거, 점수, 등급을 낸다. 명세: `harness/docs/check.md`
- **보조: 계약서 특약 확인** (`app/`, `POST /ocr` → `/extract` → `/review`). 월세·전세 계약서의 특약 위험도와 집주인에게 물어볼 질문을 만든다. 명세: `harness/docs/findings.md`

## 규칙

팀 공용 규칙은 `harness/CONVENTION.md` (로컬: `../harness/CONVENTION.md`)를 따른다. 핵심:

- 기능 브랜치는 `dev`에서 딴다. 이름은 `<타입>/<이슈번호>-<짧은-설명>` (예: `feat/12-ocr-pipeline`). `main`·`dev` 직접 푸시 금지.
- 커밋·PR 제목: `<타입>: <무엇을 했는지> (#이슈번호)`. 타입은 영어, 내용은 한국어. 제목 50자 이내, 마침표 없음.
- PR base는 `dev`, 1 이슈 = 1 PR, 변경 400줄 이하 권장. PR마다 CI(pytest, AI 도구 표시 검사)가 통과해야 한다.
- 커밋·PR에 AI 도구 표시(Co-authored-by, "Generated with")를 넣지 않는다. CI가 막는다.
- `.env`, API 키, AWS 키 커밋 금지. `.env.example`만 커밋.
- 실제 계약서·등기부·실명·주민번호·연락처·실주소를 코드, 테스트 데이터, 로그, 커밋에 넣지 않는다. 가상 샘플만 쓴다.
- 실제 정답셋(등기부 PDF, 사건번호, 실주소)은 `eval/private/`에만 둔다. git에서 제외돼 있다.
- `engine/registry/`, `app/registry.py`는 미니, `engine/market/`은 감야 담당이다. 고칠 일이 있으면 담당자에게 알린다.

## 설계 원칙

- **판단하지 않는다.** "안전하다", "돌려받을 수 있다/없다" 같은 결론은 쓰지 않는다 (대법원 2007도1039). 공공기관 기준을 통과했는지와 근거만 보여 준다. `assert_no_verdict`가 결론 표현을 막는다.
- 모든 결과에는 원문 근거를 붙인다. 엔진은 등기부 쪽·순위번호·접수일, 계약서 분석은 페이지·조항·원문 문장.
- 엔진 항목은 `checked`(통과/미통과) / `missing` / `unreadable`. 확인하지 못한 항목을 통과로 세지 않는다.
- 엔진 등급은 `확인 양호` / `주의` / `확인 필요`, 등기부 항목을 하나도 확인 못 하면 등급 없음(`null`). 기준값은 `engine/config.py`에 모은다.
- 계약서 특약 위험도는 `CAUTION`(주의) / `CHECK`(확인) / `GOOD`(양호) 세 값만 쓴다.
- 엔진 규칙·기준값을 바꾸면 `python eval/run_eval.py --answers eval/private/answers.csv --split 개발`로 다시 재고 결과를 PR에 적는다. 시험용(`--split 시험`)은 발표 전 최종 측정에만 쓴다.
- backend와의 API 형식을 바꿀 땐 먼저 harness 명세(`check.md`, `findings.md`, `api.md`)와 `scripts/export_schemas.py` 스키마를 고치고 관련자에게 알린다.
