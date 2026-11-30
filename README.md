# CERBERUS

드론 포렌식 도구 개발 저장소입니다.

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
