[한국어](README.md) | **English**

# DAFT (Drone Analysis & Forensic Tool)

![logo](docs/logo/DAFT-final-transparent.svg)

DAFT is a drone forensics tool that analyzes artifacts from drone aircraft and mobile apps, and lets you review flight paths and the flow of events together with the original aircraft.

## Supported Aircraft

| Manufacturer | Model |
| --- | --- |
| DJI | ![DJI NEO](https://badgen.net/badge/model/NEO/334155?label=) ![DJI NEO 2](https://badgen.net/badge/model/NEO%202/334155?label=) ![DJI Mavic Air 2](https://badgen.net/badge/model/Mavic%20Air%202/334155?label=) |
| HOVERAir | ![HOVERAir X1 Pro](https://badgen.net/badge/model/X1%20Pro/0F766E?label=) |
| Potensic | ![Potensic ATOM 2](https://badgen.net/badge/model/ATOM%202/0369A1?label=) |
| FIMI | ![FIMI X8 SE 2022 V2](https://badgen.net/badge/model/X8%20SE%202022%20V2/C2410C?label=) |

## Tech Stack

| Category | Tech Stack |
| --- | --- |
| Desktop UI | ![C#](https://badgen.net/badge/tech/C%23/512BD4?label=) ![XAML](https://badgen.net/badge/tech/XAML/0C54C2?label=) ![WPF](https://badgen.net/badge/tech/WPF/68217A?label=) ![.NET 10](https://badgen.net/badge/tech/.NET%2010/512BD4?label=) |
| Map & Visualization | ![WebView2](https://badgen.net/badge/tech/WebView2/0078D4?label=) ![MapLibre GL JS](https://badgen.net/badge/tech/MapLibre%20GL%20JS/396CB2?label=) ![HTML](https://badgen.net/badge/tech/HTML/E34F26?label=) ![CSS](https://badgen.net/badge/tech/CSS/663399?label=) ![JavaScript](https://badgen.net/badge/tech/JavaScript/D4A800?label=) |
| Processing & Analysis Engine | ![Python 3.14](https://badgen.net/badge/tech/Python%203.14/3776AB?label=) |
| Data Storage | ![SQLite](https://badgen.net/badge/tech/SQLite/003B57?label=) ![Microsoft.Data.Sqlite](https://badgen.net/badge/tech/Microsoft.Data.Sqlite/512BD4?label=) |
| Data Exchange | ![JSON](https://badgen.net/badge/tech/JSON/353535?label=) ![JSONL](https://badgen.net/badge/tech/JSONL/475569?label=) ![NDJSON](https://badgen.net/badge/tech/NDJSON/64748B?label=) |
| Decryption & Integrity Verification | ![cryptography](https://badgen.net/badge/tech/cryptography/8B5CF6?label=) ![SHA-256](https://badgen.net/badge/tech/SHA-256/0F766E?label=) ![CRC](https://badgen.net/badge/tech/CRC/0369A1?label=) |
| File & Format Handling | ![dfVFS](https://badgen.net/badge/tech/dfVFS/334155?label=) ![pyulog](https://badgen.net/badge/tech/pyulog/3776AB?label=) ![PyYAML](https://badgen.net/badge/tech/PyYAML/CB171E?label=) ![msgpack](https://badgen.net/badge/tech/msgpack/4B5563?label=) ![Pillow](https://badgen.net/badge/tech/Pillow/16A085?label=) |
| Development & Collaboration | ![uv](https://badgen.net/badge/tech/uv/DE5FE9?label=) ![Git](https://badgen.net/badge/tech/Git/F05032?label=) ![GitHub](https://badgen.net/badge/tech/GitHub/181717?label=) ![unittest](https://badgen.net/badge/tech/unittest/3776AB?label=) |

## Architecture

![CERBERUS architecture](docs/architecture/daft-architecture-eng.png)

## Screenshots

| 1. Evidence Registration | 2. DB Creation | 3. Main Board | 4. File Explorer |
| :---: | :---: | :---: | :---: |
| <img width="1470" src="docs/png/증거등록화면.png" alt="Evidence Registration screen" /> | <img width="1470" src="docs/png/DB생성화면.png" alt="DB Creation screen" /> | <img width="1470" src="docs/png/메인보드화면.png" alt="Main Board screen" /> | <img width="1470" src="docs/png/파일탐색기화면.png" alt="File Explorer screen" /> |

| 5. Event Timeline | 6. Flight Trajectory | 7. Record Link Map |
| :---: | :---: | :---: |
| <img width="1470" src="docs/png/사건타임라인화면.png" alt="Event Timeline screen" /> | <img width="1470" src="docs/png/비행궤적화면.png" alt="Flight Trajectory screen" /> | <img width="1470" src="docs/png/기록연결도화면.png" alt="Record Link Map screen" /> |


## Getting Started

### 1. Download the installer

[Download from GitHub Releases](https://github.com/ai-drone-forensics-lab/Cerberus-drone-forensics-tool/releases)

### 2. Run the installer

1. Download `DAFT-<version>-windows-x64-setup.exe` from the release **Assets** and run it. The source ZIP is not an installer.
2. Follow the prompts to complete the installation, then launch **DAFT**.

Requires Windows 10 version 2004 or later on x64 hardware. The installer includes
.NET and the Python analysis environment and installs WebView2 if absent. No
separate .NET SDK or Python installation is required. This applies to releases
that have an attached setup EXE.

See [Windows installer](docs/windows-installer.md) for build, validation and release instructions.

### 3. Register evidence and run the analysis

Analyzing an encrypted DJI FlightRecord requires the key and initial IV file that match the original. Download the input template from the tool, fill in the key and initial IV values, and select the completed file as input when you run the analysis.

1. Select the manufacturer and model, then register the aircraft, Android, and iOS evidence.
2. Choose a workspace on a path separate from the original evidence and click **사건 분석 시작** (Start case analysis).
3. When the analysis finishes, review the results in the dashboard, timeline, and flight map.

### 4. Open an existing analysis result

In **분석 결과 열기** (Open analysis result), select the analysis folder that was created during the analysis.
