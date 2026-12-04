**한국어** | [English](README.en.md)

# DAFT (Drone Analysis & Forensic Tool)

![logo](docs/logo/DAFT-final-transparent.svg)

DAFT는 드론 기체와 모바일 앱의 아티팩트를 분석하고, 비행 경로와 사건 흐름을 원본 아티팩트와 함께 확인 가능한 드론 포렌식 도구이다.

## 지원 기체

| 제조사 | 기종 |
| --- | --- |
| DJI | ![DJI NEO](https://badgen.net/badge/model/NEO/334155?label=) ![DJI NEO 2](https://badgen.net/badge/model/NEO%202/334155?label=) ![DJI Mavic Air 2](https://badgen.net/badge/model/Mavic%20Air%202/334155?label=) |
| HOVERAir | ![HOVERAir X1 Pro](https://badgen.net/badge/model/X1%20Pro/0F766E?label=) |
| Potensic | ![Potensic ATOM 2](https://badgen.net/badge/model/ATOM%202/0369A1?label=) |
| FIMI | ![FIMI X8 SE 2022 V2](https://badgen.net/badge/model/X8%20SE%202022%20V2/C2410C?label=) |

## 사용한 기술

| 구분 | 기술 스택 |
| --- | --- |
| 데스크톱 UI | ![C#](https://badgen.net/badge/tech/C%23/512BD4?label=) ![XAML](https://badgen.net/badge/tech/XAML/0C54C2?label=) ![WPF](https://badgen.net/badge/tech/WPF/68217A?label=) ![.NET 10](https://badgen.net/badge/tech/.NET%2010/512BD4?label=) |
| 지도·시각화 | ![WebView2](https://badgen.net/badge/tech/WebView2/0078D4?label=) ![MapLibre GL JS](https://badgen.net/badge/tech/MapLibre%20GL%20JS/396CB2?label=) ![HTML](https://badgen.net/badge/tech/HTML/E34F26?label=) ![CSS](https://badgen.net/badge/tech/CSS/663399?label=) ![JavaScript](https://badgen.net/badge/tech/JavaScript/D4A800?label=) |
| 처리·분석 엔진 | ![Python 3.14](https://badgen.net/badge/tech/Python%203.14/3776AB?label=) |
| 데이터 저장 | ![SQLite](https://badgen.net/badge/tech/SQLite/003B57?label=) ![Microsoft.Data.Sqlite](https://badgen.net/badge/tech/Microsoft.Data.Sqlite/512BD4?label=) |
| 데이터 교환 | ![JSON](https://badgen.net/badge/tech/JSON/353535?label=) ![JSONL](https://badgen.net/badge/tech/JSONL/475569?label=) ![NDJSON](https://badgen.net/badge/tech/NDJSON/64748B?label=) |
| 복호화·무결성 검증 | ![cryptography](https://badgen.net/badge/tech/cryptography/8B5CF6?label=) ![SHA-256](https://badgen.net/badge/tech/SHA-256/0F766E?label=) ![CRC](https://badgen.net/badge/tech/CRC/0369A1?label=) |
| 파일·포맷 처리 | ![dfVFS](https://badgen.net/badge/tech/dfVFS/334155?label=) ![pyulog](https://badgen.net/badge/tech/pyulog/3776AB?label=) ![PyYAML](https://badgen.net/badge/tech/PyYAML/CB171E?label=) ![msgpack](https://badgen.net/badge/tech/msgpack/4B5563?label=) ![Pillow](https://badgen.net/badge/tech/Pillow/16A085?label=) |
| 개발·협업 | ![uv](https://badgen.net/badge/tech/uv/DE5FE9?label=) ![Git](https://badgen.net/badge/tech/Git/F05032?label=) ![GitHub](https://badgen.net/badge/tech/GitHub/181717?label=) ![unittest](https://badgen.net/badge/tech/unittest/3776AB?label=) |

## 아키텍처

![CERBERUS 아키텍처](docs/architecture/daft-architecture-kor.png)


## 실행 화면

| 1. 증거 등록 | 2. DB 생성 | 3. 메인보드 | 4. 파일 탐색기 |
| :---: | :---: | :---: | :---: |
| <img width="1470" src="docs/png/증거등록화면.png" alt="증거 등록 화면" /> | <img width="1470" src="docs/png/DB생성화면.png" alt="DB 생성 화면" /> | <img width="1470" src="docs/png/메인보드화면.png" alt="메인보드 화면" /> | <img width="1470" src="docs/png/파일탐색기화면.png" alt="파일 탐색기 화면" /> |

| 5. 사건 타임라인 | 6. 비행 궤적 | 7. 기록 연결도 |
| :---: | :---: | :---: |
| <img width="1470" src="docs/png/사건타임라인화면.png" alt="사건 타임라인 화면" /> | <img width="1470" src="docs/png/비행궤적화면.png" alt="비행 궤적 화면" /> | <img width="1470" src="docs/png/기록연결도화면.png" alt="기록 연결도 화면" /> |

## 실행 방법

### 1. 설치 파일 다운로드

[GitHub Releases에서 다운로드](https://github.com/ai-drone-forensics-lab/Cerberus-drone-forensics-tool/releases)

### 2. 설치 파일 실행

1. Installer를 다운로드하여 실행한다.
2. 안내에 따라 설치를 완료한 뒤 **DAFT**를 실행한다.

### 3. 증거 등록 및 분석

DJI 암호화 FlightRecord 분석에는 원본에 대응하는 키·초기 IV 파일이 필요하므로 도구에서 입력 양식을 다운로드한 뒤 키와 초기 IV 값을 기입하고, 작성한 파일을 분석 시 입력으로 선택한다.

1. 제조사·기종 선택 후 기체·Android·iOS 증거 자료를 등록한다.
2. 원본 증거와 다른 경로에 작업 공간을 지정하고 **사건 분석 시작**을 누른다.
3. 완료 후 대시보드, 타임라인, 비행 지도에서 결과를 확인한다.

### 4. 기존 분석 결과 열기

**분석 결과 열기**에서 분석 시 생성된 분석 폴더를 선택한다.

## WPF UI 실행 및 팀 테스트

현재 프로스트 글라스 UI의 소스는 `src/Cerberus.Desktop`, Python 프로세스
연결 코드는 `src/Cerberus.EngineClient`에 있습니다.

- Windows 10 2004 이상 / Windows 11, .NET 10 SDK, Edge WebView2 Runtime이 필요합니다.
- UI와 기존 분석 DB 열기는 Python 없이 사용할 수 있습니다.
- 새 증거 폴더 분석에는 별도의 완성된 엔진 체크아웃과 그 엔진의 Python 환경이 필요합니다.
- [실행·설정·자기 데이터 테스트 방법](docs/desktop-team-testing.md)을 먼저 확인하세요.

```powershell
./eng/run-desktop.ps1
./eng/run-desktop.ps1 -OpenAnalysis 'D:/my-case' -Page timeline
./eng/run-desktop.ps1 -Check
```

기존 Common/Analysis DB와 증거 자료는 저장소에 포함하지 않습니다.
`src/Cerberus.Contracts`는 승인된 계약의 생성 DTO용 자리이며, 이번 UI는
`EngineClient`의 명시적인 내부 transport 모델을 사용합니다. API 계약이나
DB 마이그레이션을 새로 정의하지 않습니다.
