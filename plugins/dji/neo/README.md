# DJI NEO prepared DJI Fly FlightRecord profile

현재 구현은 Evidence DB가 다음 두 파일을 하나의 target으로 선택해 준다고
가정한다.

- `decoded_stream`: `FlightRecord_*.txt` 준비 바이너리
- `record_index`: 같은 디렉터리의 필수 `FlightRecord_*.index.json`

Evidence DB adapter는 두 파일의 `evidence_id`, `file_id`, snapshot SHA-256과
논리 파일명, workspace 경로를 `PreparedFlightRecordTarget`으로 넘긴다.
Evidence DB target에서는 두 snapshot hash와 binary logical name이 필수다.
hash anchor를 생략할 수 있는 `LocalPreparedFlightRecordTarget`은 로컬 개발과
합성 fixture 전용이다. 전체 증거에서
basename만 검색해 pair를 만들면 native 파일과 prepared 파일이 섞일 수 있으므로
금지한다.

## 처리 순서

```text
PreparedFlightRecordTarget
  -> framing/integrity validation
  -> DJI source-field parsing (ParsedRecord)
  -> value-preserving common mapping (MappedRecord)
  -> explicit normalization (NormalizedRecord)
```

`DjiNeoPlugin.iter_records()`는 원본 레코드 한 건씩 이 순서를 적용한다. OSD와
Custom처럼 서로 다른 source record를 최근접 결합하지 않는다.

## 지원 범위

- container: `CERBERUS-DJI-FR-DECRYPTED/1`
- original FlightRecord version: `14`
- NEO profile gate:
  - Evidence DB가 header/details에서 전달한 identity evidence 또는 verified
    Recover의 `product_type == 182`
  - detector가 제공한 `dji.model_name` 또는 Recover의 사용자 이름이 알려진
    모델명과 정확히 일치할 때 product type과 충돌하는지만 확인
  - 사용자 지정 이름은 gate가 아니며 `dji neo 2`와 prefix 매칭하지 않음
- decoded layouts:
  - type 1, 84 B: OSD prefix fields; bytes 50–83 are not guessed
  - type 5, 18 B: Custom fields and raw Unix milliseconds
  - type 13, 110 B: Recover identity fields; offset 53 clock remains unknown raw
  - type 14, 20 B: AppGPS in official latitude/longitude order

`aes_plaintext` records only reach a field decoder. The two opaque statuses are
hash-validated and represented by their envelope, locator and hashes, without
passing payload bytes to semantic code. Prepared plaintext is never unpadded
again.

## First common-field slice

Mapping never changes source values or units.

| Source field | Common key | Normalization |
| --- | --- | --- |
| OSD `longtitude` / `latitude` | `raw_longitude` / `raw_latitude` | radian × 180 / π; emitted only as a valid pair |
| OSD `height` | `raw_altitude` | decimeter / 10 → takeoff-relative meter |
| OSD `fly_time` | `raw_flight_elapsed` | decisecond / 10 → motor-start-relative second |
| Custom `date_time` | `raw_sample_time` | Unix millisecond / 1000 → UTC Unix second |
| Recover product/SN | aircraft raw keys | product lookup; serial is NUL-trim-only |

Coordinates require the source pair, nonzero pair, radian bounds,
`gps_valid=true`, and `gps_level>=3`. If any condition fails, both normalized
coordinates are `unavailable` with the same reason code; the raw mapped values
remain intact.

정규화 결과에는 loader가 문자열을 다시 해석하지 않도록
`coordinate_frame=WGS84`, `height_ref=takeoff_relative`,
`time_basis=UTC|motor_start_relative`를 구조화해 기록한다. 이 datum/origin은
byte 값만으로 새로 추측한 것이 아니라 DJI NEO profile v1이 채택한 의미이며,
적용 근거는 각 결과의 `basis_ref`로 남긴다.

## Usage

```python
from pathlib import Path
from plugins.dji import (
    EvidenceFileRef,
    PreparedFlightRecordTarget,
)
from plugins.dji.plugin import DjiNeoPlugin

target = PreparedFlightRecordTarget(
    binary=EvidenceFileRef(
        evidence_id="...",
        file_id="...",
        path=Path("workspace/prepared.txt"),
        expected_sha256="...",
        logical_name="FlightRecord_original_name.txt",
    ),
    index=EvidenceFileRef(
        evidence_id="...",
        file_id="...",
        path=Path("workspace/prepared.index.json"),
        expected_sha256="...",
        logical_name="FlightRecord_original_name.index.json",
    ),
    manifest=EvidenceFileRef(
        evidence_id="...",
        file_id="...",
        path=Path("workspace/format-manifest.json"),
        expected_sha256="...",
        logical_name="format-manifest.json",
    ),
    platform="ios",
    # Recover가 없는 파일이면 Evidence DB detector가 IdentityEvidence를 제공한다.
    identity_evidence=(),
)

for normalized_record in DjiNeoPlugin().iter_records(target):
    consume(normalized_record)
```

The production target contains three Evidence DB file references: prepared
binary, its matching index, and the collection's `format-manifest.json`.
The parser cross-checks the selected manifest entry's file name, index name,
SHA-256, byte size, record count, and per-status counts against the binary and
index. Local fixtures may omit the collection manifest with
`LocalPreparedFlightRecordTarget`.

Decoder selection includes platform, FlightRecord version, record type,
payload length, conversion status, and transform. Only registered AES plaintext
layouts are decoded. Historical `sourceFile`, `sourceTar`, and `sourceMember`
strings are retained as provenance and are never opened as paths.

Recover serials and user/device names carry a `sensitivity` marker. They remain
in the in-memory forensic snapshot; a later JSONL/Common DB writer must apply
the product's display/export masking policy. Evidence DB lookup, atomic JSONL
commit, and Common DB loading are outside this slice.

