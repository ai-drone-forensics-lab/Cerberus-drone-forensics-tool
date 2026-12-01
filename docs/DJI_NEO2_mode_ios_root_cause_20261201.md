# NEO2 비행 모드·iOS 연결 원인 검증

작성일: 2026-12-01. 이번 변경은 NEO2 플러그인과 테스트에 한정한다. UI·엔진·DB 스키마와 기존 사건 DB는 수정하지 않았다.

## 1. 비행 모드: 비트필드 미분리와 코드 의미 누락

기체 DAT type 12의 `osd_general_data.mode1`은 uint8이며, 기존 코드가 바이트 전체를 `behavior.flight_mode`에 넣었다. DJI Fly 단말 OSD 파서는 같은 위치의 하위 7비트(`payload[30] & 0x7f`)만 사용하고 있었다.

실제 사건의 연결 확정된 iOS/기체 동일 위치 표본 2,176쌍을 대조했다. 하위 7비트 적용 후 모드 코드가 **2,176/2,176 일치**했다. 이 중 기체 값 154와 iOS 값 26이 대응한 사례가 283쌍이다. 따라서 134와 154는 각각 모드 6과 26에 상위 비트가 결합된 값으로 분리한다. 상위 비트의 구체적인 의미는 확인하지 않았으며, 별도 미해석 플래그와 원본 바이트를 보존한다.

기체 파서의 원본 스냅샷은 변경하지 않는다. 정규화된 Common 값만 `raw & 127`을 적용하며 동반 로그 시계 보정에 사용하는 모드 전환도 같은 규칙을 사용한다. 상위 비트만 바뀌는 것을 비행 모드 전환으로 취급하지 않는다.

## 2. 확인한 코드 의미

수집된 원본 앱 실행 파일 `DJI_Fly_build1306_on_disk.macho`의 protobuf `uavfrproto.standard.FlightMode` enum을 직접 추출했다.

- SHA-256: `b4581262a3d6b0f4731bdd68c0844b3c4e9d91362e003fd64b377bd16b578263`
- enum descriptor 바이트 범위: `[282852428, 282852895)`
- 코드별 enum 항목 바이트 범위는 새 `normalization/flight_mode.py`와 검증 산출물에 기록했다.

| 원래 관측 값 | Common 모드 코드 | 앱 enum | 의미 |
|---|---|---|---|
| 6, 134 | 6 | GPSAtti | GPS 자세 모드 |
| 11 | 11 | AutoTakeoff | 자동 이륙 |
| 12 | 12 | AutoLanding | 자동 착륙 |
| 15 | 15 | GoHome | 홈 복귀 |
| 26, 154 | 26 | ActiveTrack | 능동 추적 모드 |
| 41 | 41 | MotorsJustStarted | 모터 시동 |
| 82 | 82 | 미확정 | 숫자 보존 |
| 86 | 86 | 미확정 | 숫자 보존 |

6·11·12·15·41은 [DJI 공식 Onboard SDK enum](https://github.com/dji-sdk/Onboard-SDK/blob/master/osdk-core/api/inc/dji_status.hpp)과도 부합한다. 해당 SDK가 오래된 다른 제품군에 쓰였다는 점 때문에 이 SDK의 미정의 값을 NEO2에 임의 확장하지 않았다. 26의 직접 근거는 수집된 앱 enum의 `ActiveTrack=26` 항목이다.

GPSAtti라는 코드 이름만으로 GPS 센서 사용의 유효성이나 실제 공중 상태를 확정하지 않는다. ActiveTrack 역시 추적 세부 동작이나 요청자, 추적 성공을 확정하는 근거는 아니다.

### 82와 86은 별도로 조사해야 하는 실제 코드

이 두 값은 상위 비트 분리 후에도 82·86이다. 따라서 134·154와 같은 비트필드 오류로 설명할 수 없다. 기체와 Android가 같은 값 82·86을 보고한 표본도 확인했다.

flight0117에서 82 전환은 2026-11-20 13:32:22.588587 KST에 관측되고, `Success to start ML SOT` 응답은 13:32:22.461471 KST로 약 0.127초 앞선다. 86은 13:32:49.433407 KST, 이후 26은 13:32:51.533032 KST에 관측된다. 82는 ML SOT 동작과 관련된 후보라는 시간상 근거가 있지만, 이 사실만으로 82의 공식 enum 이름이나 86의 의미를 확정하지 않는다. 두 코드는 현재 `code_meaning`을 만들지 않는다.

## 3. UI를 바꾸지 않고 의미를 전달하는 수정

기존 엔진은 Common `quality_json`의 해당 컬럼 `context.code_meaning`을 읽도록 이미 구현돼 있다. 플러그인이 코드북·적용 범위·코드·이름·앱 근거를 제공하지 않았던 것이 의미가 표시되지 않는 또 다른 원인이었다.

확인한 코드에 한해 이 기존 계약으로 `code_meaning`을 전달한다. 엔진은 이를 `event.reference`에 저장하고, 원래 UI도 이 reference의 label을 표시할 수 있다. 단순히 UI에서 숫자에 문구를 붙이는 변경이 아니다. 분석의 확정/미확정 판정은 그대로 유지한다.

변경 파일:

- `plugins/dji/neo2/aircraft/normalization/flight_mode.py` 신규: 비트필드 분리·검증된 코드북과 원본 근거.
- `plugins/dji/neo2/aircraft/contract_v4.py`: Common 값 및 코드 의미 전달. 정규화 v8로 캐시 구분.
- `plugins/dji/neo2/aircraft/normalization/companion_clock.py`: 모드 전환 비교 시 하위 7비트 적용.
- `plugins/dji/tests/unit/test_dji_neo2_flight_modes.py` 신규: 코드·근거·원본 보존·상위 비트만 변하는 전환 제외 검증.

현재 변경은 NEO2 기체 경로에 적용한다. 단말 플러그인의 숫자 값·시계 규칙은 이번 작업에서 변경하지 않았다.

## 4. iOS: 전체 연결 실패가 아니라 선택 비행에 대응하는 기록 부재

실제 사건: `CERBERUS_20261201_161205_b8bb1cde/case`.

| 기체 세션 | 기체 시각 KST | iOS 세션 | 결과 |
|---|---|---|---|
| 12 | 13:11:26–13:14:57 | 9 | 연결 확정 |
| 13 | 13:16:03–13:16:39 | 10 | 연결 확정 |
| 14 | 13:16:44–13:17:14 | 11 | 연결 확정 |
| 17 | 13:31:53–13:33:18 | 9·10·11 | 모두 다른 비행 후보, 연결 보류 |

연결 확정된 iOS 3건의 궤적 비교 중앙 거리는 0.00~0.01m다. 세션 17에 각 iOS 기록을 억지로 맞추면 최선의 궤적 중앙 거리도 각각 1.89m, 1.45m, 6.16m여서 동일 GNSS 표본 대응 기준인 1m를 충족하지 못한다. 같은 장소에서의 다른 비행이라는 사실과도 부합한다. 단순히 임계값을 늘려 연결할 사안이 아니다.

### 원본 백업까지 확인

추출 폴더만 확인한 것이 아니라 `DJI FLY iOS new/01_iOS_Logical_Backup/.../Manifest.db`의 `Files` 테이블도 확인했다. 해당 앱 도메인의 2026-11-20 FlightRecord 원본은 다음 4개뿐이다.

- `FlightRecord_2026-11-20_[13-11-20].txt`: 짧은 기록.
- `FlightRecord_2026-11-20_[13-11-26].txt`
- `FlightRecord_2026-11-20_[13-16-03].txt`
- `FlightRecord_2026-11-20_[13-16-44].txt`

백업 내 해시 이름으로 저장된 실제 파일 4개와 추출된 파일 4개의 SHA-256이 각각 동일함을 확인했다. 백업 명세에도 13:24·13:27·13:31대의 iOS FlightRecord는 없다. 따라서 현재 확보한 수집본에서 뒤 비행의 iOS 연결을 확정할 수 없다. 그 시간대의 iOS 원본 또는 별도의 직접 연결 근거가 추가로 필요하다. 현재 사건에서 그 뒤 비행들은 Android와 연결돼 있다.

### iOS UTC가 비어 있는 이유도 별개로 확인

단말에는 CUSTOM UTC 값이 있으나, OSD 상대시간과의 일관된 연결은 일부 파일에서 검증에 실패한다.

- 13:11:20: 유일한 주기 표본 부족. 6쌍, 최소 기준 10쌍.
- 13:11:26: `ELAPSED_CLOCK_RESET`.
- 13:16:03: `CLOCK_OFFSET_UNSTABLE`, 관측 오프셋 범위 약 2.64초.
- 13:16:44: `CLOCK_OFFSET_UNSTABLE`, 관측 오프셋 범위 약 2.937초.

UTC 연결 보류와 비행 연결 보류는 같은 문제가 아니다. 앞의 실제 비행 3개는 OSD UTC가 없어도 DAT와 동일한 궤적을 통해 이미 연결됐다. 이 시계 검증 조건을 완화한다고 존재하지 않는 뒤 비행의 iOS 기록이 생기지는 않는다.

## 5. 검증 결과와 범위

- NEO2 테스트 38개 통과.
- 실제 flight0117의 OSD·GNSS 선별 기록 2,904건을 별도 DB에 재정규화·적재하고 현재 UI가 사용하는 엔진 0.10.0으로 분석했다.
- 134가 Common 모드 6으로 저장되고, 확인된 코드의 이름과 앱 근거가 `event.reference`까지 전달됨을 확인했다. 실제 표본에서 82·86에는 의미를 임의로 추가하지 않았다.
- Common/Analysis 무결성 `ok`, 외래키 위반 0건.
- UI 소스에 이번 변경을 추가하지 않았다. 기존 코드가 읽는 계약으로 전달한 것이며, 기존 사건 DB는 변경하지 않았다.
- 기계 결과: `.local/neo2-mode-ios-research/report.json` (`passed: true`). 동일 위치 모드 대조: `paired_modes.json`. 직접 추출한 앱 enum: `native_codebook.json`.
- 재현 스크립트: `.local/verify_neo2_mode_ios.py`. 현재 수집본과 기존 매핑 산출물이 필요하며, 각 실행은 별도 검증 폴더를 생성한다.
- 전체 Android/iOS/기체를 원본부터 다시 실행한 검증은 아니다. 실제 비행 모드 전체가 해석됐다고 주장할 수 없으며, 특히 82·86의 정식 명칭은 미확정이다.

## 6. 추가 전환 로그 조사

후속 구현(2026-12-02): 이 절은 파서 확장 전의 조사 기록이다. 이후 NEO2 parser 1.3.0 / mapping v3 / normalization v9에서 StateMot·StateSpotlight, Target Manager 상태·임무 전환, Motion 전환을 추가했다. 구현 및 검증 범위는 `plugins/dji/neo2/aircraft/README.md`의 companion transitions 절을 참고한다. 82·86의 공식 enum은 여전히 미확정이다.

같은 flight0117 원본의 `dji_perception/1`에서 다음 기록을 추가 확인했다. 로그의 숫자는 파일별 원래 elapsed 초이며, 검증 없이 서로 같은 시계로 간주하지 않는다.

### Target Manager: SOT 상태 머신과 Spotlight 임무 명시

`target_manager.log`:

- 13874행 / 501.161: `SOT_INDEX index=11 mission_type=10` 시작 요청.
- 13875행 / 501.162: `mission_type change from TK_TAILGATE to TK_SPOTLIGHT`.
- 13877행 / 501.162: `MOT -> WAIT_SEND_SOT`.
- 13879행 / 501.163: `WAIT_SEND_SOT -> WAIT_SOT_STATUS`.
- 13889행 / 501.273: `WAIT_SOT_STATUS -> WAIT_SOT_RESULT`.
- 13904행 / 501.316: `WAIT_SOT_RESULT -> SOT`.
- 13906행 / 501.317: `Success to start ML SOT`.
- 13924행 / 501.430: `[SOT] te=0 ... atti=1 pos=0`.
- 13976행 / 502.430: `[SOT] te=1 ... atti=1 pos=1`.
- 15141행 / 528.430 및 15254행 / 530.430: 여전히 `[SOT]` 결과를 출력한다.
- 16376행 / 551.796: `Cancel running SOT ... (SOT -> WAIT_MOT_STATUS)`.

이는 단순 성공 응답보다 상세한 근거다. 해당 명령의 대상 index, 임무 전환 이름, SOT 상태 진입과 지속까지 추적할 수 있다. Target Manager는 기존 독립 전환 근거로 검증된 DAT 보정값 +0.062747656초와 추정 불확실도 0.1초를 사용한다. 불확실도는 엄밀한 최대 오차 보증이 아니다.

### Focus Track: 명시적인 Spotlight 진입·종료

`focus_track.log`:

- 440행 / 530.274: `user start handheld tracking`.
- 447행 / 530.281: `StateMot pre-process`.
- 451행 / 530.282: `start spotlight by handheld`.
- 457행 / 530.301: `StateSpotlight pre-process`.
- 459~460행 / 530.302: `StateSpotlight process`, `handheld start spotlight`.
- 478행 / 538.251: `StateSpotlight post-process`.
- 509~512행 / 538.292: 다시 `StateSpotlight` 진입.
- 550~551행 / 547.492: handheld tracking 요청 및 `handheld is transition mode but cam still recording, stop!` 진단.

현재 Focus Track 상태 추출 규칙은 `StateStandby`, `StateFollowing`, `StateTracking`만 대상으로 하므로 `StateMot`와 `StateSpotlight`는 별도의 파서 확장 검토 대상이다. 이 추가 조사에서는 생산 파서나 코드북을 변경하지 않았다.

### Motion: 별도 제어 모드 전환

`fl_motion_devices.log`:

- 326행 / 530.256: `ctrl_mode changed: 6 -> 85`.
- 330행 / 538.252: `ctrl_mode changed: 85 -> 26`.

이것은 OSD `mode1`의 82·86 전환이 아니라 **ctrl_mode 85** 전환이다. 같은 숫자 체계로 합치거나 `85=86`으로 간주할 근거는 없다.

### 82·86 해석에 주는 제약

DAT 원래 boot elapsed의 82 시작은 501.506864초, 86 시작은 528.346792초, 26 복귀는 530.446695초다. 위 DAT/Target Manager 보정으로 옮기면 각각 Target Manager 축에서 약 501.444, 528.284, 530.384초다.

- 82 진입 전후의 실제 임무가 TK_SPOTLIGHT이고 ML SOT가 시작됐다는 근거가 추가됐다. 따라서 `Spotlight 임무에서 ML SOT가 동작한 구간과 연관된 코드`라는 후보 해석은 이전보다 강하다.
- 86 및 이후 26 구간에도 Target Manager의 SOT 출력이 계속된다. 따라서 `86=추적 종료` 또는 `82만 SOT이고 26은 SOT가 아님`이라는 단순 해석은 이 기록과 맞지 않는다.
- mission_type, SOT 내부 상태, Focus Track 상태 이름, ctrl_mode, OSD mode1은 서로 다른 계층의 값이다. 현재 확보한 로그에 `OSD mode1 82 = 이름`, `OSD mode1 86 = 이름`을 직접 선언한 항목은 확인하지 못했다.

추가 근거 원문, 행 번호, 바이트 위치, SHA-256: `.local/neo2-mode-ios-research/transition_evidence.json`.
