# HOVER 검증용 Evidence 등록

`eng/register_hover_validation.py`는 사용자가 지정한 준비된 HOVER 파일을 새 Evidence DB에 등록하는 **로컬 검증 도구**다. 제조사 탐지기나 제품용 증거 등록기 구현을 의미하지 않는다. 공통 파서는 이 도구가 만든 `READY` ParsingTarget을 받는 시점부터 실행한다.

등록 도구는 파일을 파싱하지 않으며 등록 직후 모든 DB의 `parse_run`은 0행이다. Common DB와 Analysis DB는 만들지 않는다.

## 입력

검증할 파일만 JSON manifest에 명시한다. 경로는 절대 경로이며 `source`는 `source_root` 안에 있어야 한다. 동일한 `(source_platform, source_root)`를 한 입력으로 묶는다. Evidence DB마다 `input_source`는 정확히 1행이며, 입력별 DB들은 동일한 `case_id`를 사용한다.

```json
{
  "samples": [
    {
      "name": "aircraft-package-metadata",
      "source_platform": "aircraft",
      "source_root": "D:/CERBERUS_DATA/prepared/hover-aircraft",
      "source": "D:/CERBERUS_DATA/prepared/hover-aircraft/system/package.info",
      "classification": "native-prepared",
      "source_note": "기존에 준비된 추출 파일; 이번 검증에서 이미지 재추출하지 않음",
      "reader_id": "text-key-value-v1",
      "options": {"delimiter": ":"}
    }
  ]
}
```

`classification`은 실제 준비 파일 `native-prepared` 또는 인공 테스트 `synthetic`을 명시한다. 기존 Common DB 등에서 생성한 비교 자료는 이 등록 도구에 넣지 않는다. `reader_id`와 `options`는 검증할 공통 리더의 명시적인 정의이며 제조사 전용 디코더를 포함하지 않는다. JSON 키 경로, SQLite 테이블/읽기 쿼리, CSV 인코딩/구분자/헤더 등은 실제 파일에 맞는 리더 옵션으로 제공한다.

SQLite DB 옆에 WAL/SHM이 존재하면 다음처럼 반드시 선언한다. 이름과 경로는 원본 DB에 인접한 실제 파일이어야 한다. 준비된 파일 세트의 복사이며 활성 데이터베이스의 원자적 획득을 제공하지 않는다.

```json
"companions": {
  "wal": "D:/CERBERUS_DATA/prepared/hover-android/databases/app.db-wal",
  "shm": "D:/CERBERUS_DATA/prepared/hover-android/databases/app.db-shm"
}
```

## 등록 실행

등록에 사용할 팀 DDL을 별도 파일로 지정하고, 가져온 commit/ref와 파일의 SHA-256을 명시한다. 이 도구는 네트워크로 DDL을 가져오거나 migration을 수정하지 않는다. SHA-256은 입력받은 파일 바이트 기준이며 줄바꿈 변환도 해시를 바꾼다.

```powershell
engine/.venv/Scripts/python.exe eng/register_hover_validation.py `
  --samples .local/hover-native-samples.json `
  --output .local/hover-registration `
  --ddl .local/upstream/develop-b23daaeb/0001_init.sql `
  --ddl-source-ref develop@b23daaeb0a9d6ca9e1d2b7832ac43c82ebf33aad `
  --ddl-sha256 8f631cc6f5e308ccc76b7f0c0dc2f0f4e117c777ae12d2ce967aa1ea13e28501
```

매번 UUID 하위 폴더를 새로 만들며 기존 결과를 덮어쓰지 않는다. 기본 파일 크기 제한은 파일당 64 MiB이며 `--max-file-bytes`로 지정할 수 있다. 원본은 읽기만 하고 64 KiB 단위로 해시·복사한다. 원본 복사 전/후와 작업 사본의 SHA-256을 대조한다. 전체 입력 이미지의 해시를 다시 계산했다는 의미는 아니다. 이미지/압축파일, 심볼릭 링크, junction/reparse 경로, 원본 root 내부의 출력 경로는 거부한다.

## 출력과 파서 실행

출력 `registration-manifest.json`의 `groups`는 입력별 DB·작업 경로·파일 UUID·전체 상대 경로·target 목록을 연결한다. 같은 입력에서 동일 파일을 다른 리더 옵션으로 읽으면 `file_entry`를 재사용한다. 샘플별 프로필은 `verification.hover.*`이며, 생성된 `verification-plugins/plugin.py`는 공통 리더 정의만 내보낸다.

```text
<new-uuid>/
  registration-manifest.json
  samples-manifest.json
  verification-plugins/{plugin.py,definitions.json}
  aircraft-01/
    evidence.sqlite
    work/system/package.info
    targets/<target-id>.files.json
  android-02/...
```

manifest 내 `evidence_db`, `work_dir`, `plugin_path`는 manifest 폴더 기준이다. `groups[].targets[].file_map`은 해당 `groups[].folder` 기준이며 파일 UUID를 그 그룹의 `work_dir` 내부 상대 경로로 매핑한다. 서로 다른 디렉터리의 동일 basename을 합치지 않는다.

다음 입력은 `registration-manifest.json`에서 선택한 한 그룹과 target의 값을 사용한다. 등록 manifest 자체는 기존 단일 fixture용 `--manifest` 입력이 아니다.

```powershell
engine/.venv/Scripts/python.exe -m cerberus_engine `
  --evidence-db <group-evidence.sqlite> --work-dir <group-work> `
  --target-id <target-uuid> --file-map <target.files.json> `
  --plugin <verification-plugins/plugin.py> --summary <new-summary.json>
```

원본 provenance, DDL ref/hash, 명시적 정의, 분류, 파일 역할과 등록 감사 이력을 보존한다. `registration-manifest.json`이 생성된 완성 폴더만 후속 검증에 사용한다. 복사 중 오류가 발생한 UUID 폴더는 불완전한 검증 산출물로 남을 수 있다.

## 등록 전체 검증

모든 DB의 `parse_run`이 0행인 새 등록본에 다음을 한 번 실행한다. 출력은 존재하지 않는 새 폴더로 지정한다.

```powershell
engine/.venv/Scripts/python.exe eng/verify_hover_registration.py `
  --registration-manifest <new-uuid>/registration-manifest.json `
  --output .local/hover-verification/new-result
```

등록 manifest의 generic plugin만 로드하고 모든 target을 `ParserService.stream`으로 실행한다. DB 무결성·FK·입력 1행, target당 첫 실행 1건, 실제 상태·기록 수, 등록 파일의 원본·작업 사본 SHA-256을 실행 전후 확인한다. 재실행하려면 새로 등록한다. 기존 실행 이력이 있는 DB를 다시 실행하지 않는다.

`RESULTS.md`는 한국어 요약, `summary.json`은 실제 파싱 상태·진단·검사 결과·파일 해시·DB 행 집계, `records-preview.json`은 성공한 target별 최대 2건의 원시값·위치 미리보기다. 실패한 파싱의 중간 기록은 미리보기에 포함하지 않는다. 이 도구는 원시값 전체의 독립적인 정답 대조를 대신하지 않는다.

샘플 manifest에 `expected_status`(기본 `SUCCEEDED`), `expected_error_code`, `expected_record_count`를 선택적으로 명시할 수 있다. 예를 들어 손상된 ULog 검증은 `"expected_status": "FAILED", "expected_error_code": "PARSE_CORRUPT_RECORD"`로 정의한다. 기대한 실패를 확인하면 검증은 `PASS`지만 파싱 상태는 `FAILED`이며, 한국어 요약도 **파싱 성공**과 **예상 실패 확인**을 구분한다.

## 테스트

```powershell
engine/.venv/Scripts/python.exe -m unittest discover -s tests/e2e -p test_hover_registration.py -v
```

인공 파일로 DB당 입력 1행, DB 간 case 연결, 등록 직후 실행 0건, 경로·원본 해시 보존, 파일 재사용, generic plugin과 ParserService 연결, WAL 명시, DDL 해시 및 경로·크기 제한을 확인한다.
