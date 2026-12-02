# FIMI 메타데이터 복원 검증 (#202 후속)

## 변경 범위

이 변경은 #197 위에 쌓는 플러그인 후속 변경이다. 분석 엔진의 충격 판정(#203)과 UI는 수정하지 않는다. 공용 탐지 카탈로그의 변경도 FIMI 아티팩트 선택에 한정한다.

- **iOS AR1002:** 기존 FD 복호화와 52바이트 FF:5A 파서에 도달하지 못하던 FIM18의 확장자·경로·검증 분기를 연결했다. Android의 빈 AR1002를 비어 있지 않은 지원 로그로 승격하지 않는다. 원본 범위와 복호화된 필드 위치를 보존하며, AR1002 본문의 미확정 의미는 해석하지 않는다.
- **Android SecurePreferences:** SHA-256 논리 키 이름과 파일 내 AES-128/HMAC-SHA256 키 표현을 확인하고 모든 암호문 항목의 HMAC을 검증한 뒤 알려진 계정 필드만 복호화한다. 이메일과 FIMI ID 이외의 토큰·자격 증명 및 키 자료를 복호화 산출물에 내보내지 않는다. 변조·중복 이름·복수 키 후보·잘못된 패딩은 거부한다. 로그인 입력이 전화번호이면 원시 필드로 보존하되 `account_email`로 투영하지 않는다.
- **iOS 백업:** 등록된 iOS 원본 `Info.plist`에서 기기 모델과 OS, FIMI 설치 및 내장 iTunesMetadata의 앱 표시 버전을 읽는다. `CFBundleShortVersionString`과 빌드 버전은 구분한다. Common `device.model/platform`, `app_info.app_id/app_version`으로 투영하고 OS 버전은 출처가 있는 quality metadata와 파싱 스냅샷에 보존한다. Common v5에는 별도 OS 버전 열이 없어 스키마를 임의로 확장하지 않았다.
- **설정:** 알려진 `data.<component>.version` 및 `data.<setting>.newValue`를 타입·중복 키 검사를 거쳐 읽는다. 펌웨어 값은 원시 정수 리비전이고, 설정은 해당 플랫폼의 보고 스냅샷이다. 비행 측정값이나 설정 적용 명령으로 취급하지 않는다.

## 설정 메타데이터 계약

Common `source_record.record_locator.fimi_settings`와 `scenario-observations.json.settings_snapshots`에 `fimi.source-settings.v1`을 보존한다. `firmware`와 `configuration`의 각 항목은 원시 값, 의미의 한계, 필드 위치를 가진다. `source.snapshot_pointer`는 해당 정규화 JSONL 레코드의 `parsed_snapshot`을 가리킨다. 원본 파일과 복호화 범위는 같은 레코드의 출처/디코더 참조로 연결된다.

수치 설정의 `unit_status`는 `unconfirmed`, Boolean은 `not_applicable`이다. 특히 iOS `returnHeight=134.56036`을 Android의 30m 설정으로 바꾸거나 표준 고도 측정값으로 내보내지 않는다. 원문에 없는 옵션은 기본값으로 채우지 않는다. 이 메타데이터를 기존 UI의 표준 비행 측정값 요약으로 자동 표시하는 변경은 포함하지 않는다.

## 무결성과 계정 해석의 한계

SecurePreferences의 HMAC은 **같은 파일 안의 키를 사용한 파일 내부 무결성**이다. 파일과 키를 함께 바꿀 수 있는 주체에 대한 진위 인증이나 계정 소유권 증명이 아니다. FIMI ID와 playback 경로의 계정 ID를 대조할 수 있도록 값과 출처를 남긴다. 이메일의 대소문자가 다를 수 있으므로 원문을 유지하며, 대소문자를 무시한 비교를 권위 있는 계정 식별 근거로 승격하지 않는다.

## 실제 원본 검증 (2026-12-02 KST)

기존 전체 재분석 케이스의 원본 아카이브에서 선택한 **17개 파일의 바이트 동일 사본**을 새 케이스에 등록하고 공개 API의 탐지 → 파싱 → 매핑 → 정규화 → Common 적재를 실행했다. 각 사본의 SHA-256은 기존 Evidence의 등록된 멤버 해시와 대조했다. 전체 515,699행 비행 데이터를 다시 실행한 검증은 아니다.

| AR1002 원본 라벨 | 프레임 | 첨부 복호화 참조와 전체 바이트 비교 |
|---|---:|---|
| 2026-10-30 13:46:48 | 238 | 일치 |
| 2026-10-30 13:52:14 | 118 | 일치 |
| 2026-10-30 13:57:07 | 106 | 일치 |
| 2026-10-30 13:59:25 | 287 | 일치 |
| 2026-10-30 14:05:40 | 288 | 일치 |
| 2026-10-30 14:11:00 | 41 | 일치 |

- AR1002 합계 1,078프레임. 알려진 본문 경계·패딩·재암호화·원본 범위가 검증되지만, 내부 프로토콜 CRC 전체가 검증됐다는 뜻은 아니다.
- 계정: 18/18 HMAC 검증, FIMI ID가 iOS playback 계정 폴더와 일치. 이메일 원문은 대소문자가 달라 그대로 보존했다.
- 단말: `iPhone9,4`, OS `15.8.8`; 앱 표시 버전 `1.0.28`.
- 전체 설정 스냅샷 9개(각 로그의 초기 전체 스냅샷)가 구조화되어 Common/파생 보고서에 보존된다. 모든 후속 증분 응답의 의미나 적용 시점을 복원했다는 뜻은 아니다.
- 선택 대상 17개, 원본 레코드 1,199행, 정규화 실패 0, Common 거부 0, 플로 진단 없음.
- 실행/해시/원본 참조: 로컬 `D:\CERBERUS_DATA\CERBERUS_PR197_198_199_20261202\audit\plugin-202\actual-verification.json`. 민감한 실데이터 파일은 저장소에 커밋하지 않는다.

## 버전과 재사용

FIM06 탐지 규칙 v3는 v1·v2를 재탐지하고, FIM18 v2는 v1을 재탐지한다. FIM20은 백업 메타데이터 전용 규칙이다. 새 메타데이터/설정 프로파일은 mobile-v6를 사용하고 비행 playback 파서 버전은 유지한다. 매핑은 `fimi.mapping.v5`, Common loader는 `fimi.common.v16.app-metadata`, 파생 보고서는 `fimi.scenario-observations.v3`이다. 기존 v1~v4 매핑은 이전 규칙으로 계속 읽고, v4 결과에 새 메타데이터 규칙을 소급 부여하지 않는다.

## 남은 범위 (#202를 닫지 않는 이유)

- BOX의 `ai_vision_on`/`trk_status` 1/20은 미검증 가설이다. SDK `FollowCVErrorCode`의 값 영역과 BOX 20을 동일시할 근거가 없으므로 `tracking.target_present/absent`로 승격하지 않는다. 물리적 대상 상실·동일 대상 재획득은 추가 프로토콜/펌웨어 근거가 필요하다.
- BOX 스틱의 하드웨어 범위·중립/데드밴드·방향은 검증 전이다. 모바일의 확인된 정확한 중립 규칙을 BOX에 복사하지 않는다.
- Android 표시 버전 `V1.0.44.20302`를 증명할 APK가 현재 수집 아카이브에 없다. 설치 캐시의 versionCode `44`를 해당 문자열로 바꾸지 않는다. 기체 제조사/모델도 선택한 프로파일만으로 관측 사실로 채우지 않는다.
- BOX 61/63의 구면 거리 합은 148.1621/119.6599m이며 문서의 150.4/121.2m와 다르다. 파일/시각 순서와 0x32 좌표를 대조해도 문서값이 재현되지 않았다. BOX 계산 스크립트/표본 기준을 확보하기 전 임의 보정하지 않는다. 전체 0x32 표본의 고도·롤 극값과 문서의 구간별 값도 구분한다.

## 테스트

```powershell
$env:PYTHONPATH = "$PWD;$PWD/engine/src"
python -m unittest discover -s engine/tests/integration -p test_fimi_metadata_coverage.py -v
```

신규 통합 테스트 10개와 공용 탐지 회귀 40개는 모두 통과했다. 정상 복원, 원본 범위, HMAC 변조, 중복/복수 키, 자격 증명 비노출, 전화번호 처리, 미지원/빈/잘린 AR1002, 다른 앱/잘못된 수집 플랫폼의 메타데이터 배제, 설정 중복값 제외를 검사한다. FIMI 관련 회귀는 148개 중 147개 통과했다. `test_direct_box_codes_and_ordered_groups_share_the_normalized_record`는 변경 전 통합 소스에서도 같은 좌표 기대값 차이로 실패한다. 이 기존 실패를 숨기거나 이 변경에서 공간 기준 정책을 바꾸지는 않았다.
