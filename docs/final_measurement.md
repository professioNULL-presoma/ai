# 시험용 최종 측정 절차

발표 전 시험용 22건(피해 12 · 정상 10)을 한 번만 잰다. 기능 동결(12/26) 뒤 12/26~27에 진행하고, 결과는 숫자가 낮아도 그대로 발표에 쓴다. 숫자를 보고 엔진을 고친 뒤 다시 재지 않는다.

## 1. 측정 전

- [ ] 동결 커밋을 정한다. `dev`의 최신 커밋 해시를 팀 채널에 먼저 남기고 그 커밋에서만 잰다.
  ```
  git fetch origin && git checkout --detach origin/dev
  git rev-parse --short HEAD
  ```
- [ ] 작업 트리가 깨끗한지 확인한다. `engine/`이나 `eval/run_eval.py`에 변경이 있으면 기록에 `-dirty`가 붙는다.
  ```
  git status --porcelain -- engine eval/run_eval.py
  ```
- [ ] `.env`에 외부 조회 키가 있는지 값을 출력하지 않고 확인한다. `JUSO_CONFM_KEY`, `DATA_GO_KR_SERVICE_KEY`, `VWORLD_API_KEY`, `VWORLD_DOMAIN`이 필요하다.
  ```
  grep -oE "^(JUSO_CONFM_KEY|DATA_GO_KR_SERVICE_KEY|VWORLD_API_KEY|VWORLD_DOMAIN)=." .env | cut -d= -f1
  ```
- [ ] 정답 파일 해시를 남긴다. 측정 뒤 `summary.json`의 `answers_sha256`과 같아야 한다.
  ```
  shasum -a 256 eval/private/answers.csv
  ```
- [ ] 전체 테스트를 통과시킨다. `python -m pytest -q`

## 2. 외부 조회 상태 확인 (개발용)

시험용을 돌리기 전에 같은 커밋에서 개발용을 한 번 돌려 외부 API가 정상인지 본다. 개발용은 여러 번 돌려도 된다.

```
python eval/run_eval.py --answers eval/private/answers.csv --split 개발 --live-market --user-checks all_pass
```

마지막 개발용 측정(PR #60, `d52ce77`)과 비교해 미확인 비율이 크게 늘었으면 API 장애일 수 있다. 장애가 풀릴 때까지 시험용을 돌리지 않는다.

## 3. 시험용 측정 (한 번)

두 시나리오를 같은 커밋에서 연달아 돌린다. `--no-record`를 붙이지 않는다. 두 실행 모두 `eval/private/runs/`에 남는다.

```
python eval/run_eval.py --answers eval/private/answers.csv --split 시험 --live-market --user-checks none
python eval/run_eval.py --answers eval/private/answers.csv --split 시험 --live-market --user-checks all_pass
```

- 발표 숫자는 `all_pass`의 피해 재현율과 정상 오경보율이다. `none`은 사용자 확인 없이 자료만으로 얼마나 확인되는지 보여 주는 참고값이다.
- 다시 돌려도 되는 경우는 외부 API 장애(타임아웃·인증 오류)로 결과가 비정상인 경우뿐이다. 다시 돌렸으면 이유와 두 실행의 `run` 이름을 기록에 함께 적는다.
- 결과가 마음에 들지 않는다는 이유로 기준값을 바꾸거나 다시 돌리지 않는다.

## 4. 기록과 공유

- `eval/private/runs/<시각>/summary.json`에서 `git_commit`, `answers_sha256`, `user_checks`가 맞는지 확인한다.
- 팀 채널과 ai 레포 이슈에는 집계 숫자만 올린다. 주소, 사건번호, 매물별 결과는 올리지 않는다.

| 항목 | 사용자 체크 비움 | 4개 통과 가정 |
| --- | ---: | ---: |
| 피해 재현율 (주의 이상) | | |
| └ 근거 부족 제외 | | |
| 정상 오경보율 | | |
| └ 근거 부족 제외 | | |
| 자동 확인 7개 미확인 비율 | | |

- 발표 13번 장의 두 `00%`에 `all_pass`의 피해 재현율과 정상 오경보율을 넣는다.

## 5. 발표에서 함께 말할 한계

- 사용자 체크 4개는 평가에 사용자가 없어 모두 통과로 가정했다. 피해 매물에도 유리한 가정이다.
- 최근 소유권 이전은 공식 기간 기준이 없어 날짜만 보여 주고 점수에 넣지 않았다.
- 위반 건축물은 공공 API에 자료가 없어 확인하지 못했다.
- 정상 매물은 등기부상 2년 무사고라는 뜻이고, 피해 매물은 경매까지 간 사례만 포함한다.
