-- COMMON DB 초기 스키마
--
-- 기준 명세: 명세 통합
--   2.1 설계 규칙, 5.3 상태 전이, 5.4 실패 및 재실행 규칙, 7.6 공통 오류 처리,
--   8.3 값 상태, 8.4 매핑 규칙, 8.5 CommonRecord, 8.6 JSONL 필드와 Common DB 대응,
--   8.7 정규화 규칙, 9.3 Common DB 스키마, 9.5 DB 간 논리 참조, 9.6 PK·FK·UNIQUE·NULL 정책,
--   10.1 Common DB 입력 조건
--
-- 대상 엔진: SQLite 3.37 이상 (STRICT 테이블)
-- 연결마다 다음 두 PRAGMA를 실행해야 제약이 모두 동작한다.
--   PRAGMA foreign_keys = ON;      FK 검사
--   PRAGMA recursive_triggers = ON; INSERT OR REPLACE가 행을 지울 때도 append-only 트리거 실행
-- 적재 코드는 append-only 테이블에 INSERT OR REPLACE를 쓰지 않는다.
--
-- 작성 규칙
-- - ID는 TEXT. UUID를 기본으로 하며 UUID version과 ULID 선택은 명세 9.6의 TODO 항목이다.
-- - 시각은 UTC ISO 8601 문자열이며 Z로 끝난다(7.6.1). 예: 2026-11-23T03:00:00Z, 2026-11-23T03:00:00.123Z
--   시간대 오프셋(+09:00), 존재하지 않는 날짜·시각, 24시, 윤초(60초)는 거부한다.
-- - JSON 열은 TEXT이고 json_valid()로 검사한다.
-- - Evidence DB를 가리키는 열은 논리 참조이므로 FK를 걸지 않는다(2.1, 9.5, 9.6).
--   input_source_id, source_parse_run_id, source_parse_target_run_id, source_file_ref,
--   evidence_snapshot_ref, source_parse_diagnostic_ref
-- - CHECK로 고정한 상태 값은 명세가 표로 제시한 값(5.3, 8.3, 8.4, 8.7)뿐이다.
--   명세상 승인 전 제안 값이므로 계약 승인에서 바뀌면 새 migration으로 반영한다.
--   값 목록이 명세에 없는 상태 열은 CHECK 없이 두고 주석에 미확정으로 적는다.


-- 1. 키 사전 ------------------------------------------------------------------

-- 공통 키와 분석 키의 정의 (9.3 key_definition)
CREATE TABLE key_definition (
    key_definition_id   TEXT PRIMARY KEY,
    key_type            TEXT NOT NULL
                        CHECK (key_type IN ('common', 'analysis')),
    key_name            TEXT NOT NULL,          -- 예: raw_latitude
    schema_version      TEXT NOT NULL,          -- 키 사전 계약 버전
    expected_type       TEXT NOT NULL,
    cardinality         TEXT NOT NULL,          -- 값 목록 미확정
    category            TEXT,
    UNIQUE (key_type, key_name, schema_version)
) STRICT;


-- 2. 매핑 규칙 ----------------------------------------------------------------

-- 매핑 규칙 묶음 (9.3 mapping_ruleset)
CREATE TABLE mapping_ruleset (
    mapping_ruleset_id  TEXT PRIMARY KEY,
    name                TEXT NOT NULL,
    version             TEXT NOT NULL,
    content_hash        TEXT NOT NULL,
    status              TEXT NOT NULL,          -- 값 목록 미확정
    published_at        TEXT
                        CHECK (published_at IS NULL OR (published_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                  AND NOT published_at GLOB '*[^0-9TZ:.-]*'
                                  AND strftime('%Y-%m-%dT%H:%M:%S', published_at) IS substr(published_at, 1, 19)
                                  AND substr(published_at, 12, 2) <= '23')),
    UNIQUE (name, version)
) STRICT;

-- 매핑 조건 하나 (9.3 mapping_rule, 8.4)
-- platform + record_kind + 정확한 field_path로 후보 규칙을 찾는다.
CREATE TABLE mapping_rule (
    mapping_rule_id     TEXT PRIMARY KEY,
    mapping_ruleset_id  TEXT NOT NULL REFERENCES mapping_ruleset (mapping_ruleset_id),
    key_definition_id   TEXT NOT NULL REFERENCES key_definition (key_definition_id),
    rule_code           TEXT NOT NULL,          -- CommonRecord mappings[].rule_id 값 (8.5)
    platform            TEXT NOT NULL
                        CHECK (platform IN ('aircraft', 'android', 'ios')),
    record_kind         TEXT NOT NULL,
    field_path          TEXT NOT NULL,
    condition_spec      TEXT
                        CHECK (condition_spec IS NULL OR json_valid(condition_spec)),
    status              TEXT NOT NULL,          -- 값 목록 미확정
    UNIQUE (mapping_ruleset_id, rule_code),
    UNIQUE (mapping_ruleset_id, mapping_rule_id),   -- mapping_result 복합 FK 대상
    UNIQUE (mapping_rule_id, key_definition_id)     -- mapping_result 복합 FK 대상
) STRICT;

CREATE INDEX ix_mapping_rule_lookup
    ON mapping_rule (mapping_ruleset_id, platform, record_kind, field_path);


-- 3. 정규화 규칙 --------------------------------------------------------------

-- 정규화 규칙 묶음 (9.3 normalization_ruleset)
CREATE TABLE normalization_ruleset (
    normalization_ruleset_id TEXT PRIMARY KEY,
    name                     TEXT NOT NULL,
    version                  TEXT NOT NULL,
    content_hash             TEXT NOT NULL,
    status                   TEXT NOT NULL,     -- 값 목록 미확정
    published_at             TEXT
                             CHECK (published_at IS NULL OR (published_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                  AND NOT published_at GLOB '*[^0-9TZ:.-]*'
                                  AND strftime('%Y-%m-%dT%H:%M:%S', published_at) IS substr(published_at, 1, 19)
                                  AND substr(published_at, 12, 2) <= '23')),
    UNIQUE (name, version)
) STRICT;

-- 변환 규칙 하나 (9.3 normalization_rule)
CREATE TABLE normalization_rule (
    normalization_rule_id    TEXT PRIMARY KEY,
    normalization_ruleset_id TEXT NOT NULL REFERENCES normalization_ruleset (normalization_ruleset_id),
    key_definition_id        TEXT NOT NULL REFERENCES key_definition (key_definition_id),
    rule_code                TEXT NOT NULL,
    input_unit               TEXT,
    output_unit              TEXT,
    condition_spec           TEXT
                             CHECK (condition_spec IS NULL OR json_valid(condition_spec)),
    transform_spec           TEXT NOT NULL      -- 변환식과 매개변수
                             CHECK (json_valid(transform_spec) AND json_type(transform_spec) = 'object'),
    UNIQUE (normalization_ruleset_id, rule_code),
    UNIQUE (normalization_ruleset_id, normalization_rule_id)   -- normalization_result 복합 FK 대상
) STRICT;


-- 4. 실행 ---------------------------------------------------------------------

-- 매핑·정규화·적재 실행 한 번 (9.3 common_run, 5.1)
-- 상태 열은 조회용 projection이며 갱신할 수 있다(2.1). 행 삭제는 금지한다(5.4).
CREATE TABLE common_run (
    common_run_id            TEXT PRIMARY KEY,
    input_source_id          TEXT NOT NULL,     -- Evidence input_source 논리 참조
    source_parse_run_id      TEXT NOT NULL,     -- Evidence parse_run 논리 참조
    mapping_ruleset_id       TEXT NOT NULL REFERENCES mapping_ruleset (mapping_ruleset_id),
    normalization_ruleset_id TEXT NOT NULL REFERENCES normalization_ruleset (normalization_ruleset_id),
    parser_ruleset_version   TEXT NOT NULL,     -- 입력 ParsedRecord의 parser_ruleset_version (8.2)
    common_schema_version    TEXT NOT NULL,     -- 이 실행이 따른 Common 계약 버전
    config_hash              TEXT NOT NULL,
    run_status               TEXT NOT NULL
                             CHECK (run_status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'PARTIAL',
                                                   'FAILED', 'CANCEL_REQUESTED', 'CANCELLED')),
    idempotency_key          TEXT NOT NULL UNIQUE,   -- Common 중복 적재 차단 (5.4). API Idempotency-Key와 별개 (11.4)
    created_at               TEXT NOT NULL
                             CHECK ((created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                  AND NOT created_at GLOB '*[^0-9TZ:.-]*'
                                  AND strftime('%Y-%m-%dT%H:%M:%S', created_at) IS substr(created_at, 1, 19)
                                  AND substr(created_at, 12, 2) <= '23')),
    started_at               TEXT
                             CHECK (started_at IS NULL OR (started_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                  AND NOT started_at GLOB '*[^0-9TZ:.-]*'
                                  AND strftime('%Y-%m-%dT%H:%M:%S', started_at) IS substr(started_at, 1, 19)
                                  AND substr(started_at, 12, 2) <= '23')),
    completed_at             TEXT
                             CHECK (completed_at IS NULL OR (completed_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                  AND NOT completed_at GLOB '*[^0-9TZ:.-]*'
                                  AND strftime('%Y-%m-%dT%H:%M:%S', completed_at) IS substr(completed_at, 1, 19)
                                  AND substr(completed_at, 12, 2) <= '23')),
    -- 종료 상태일 때만 completed_at이 있다.
    CHECK ((run_status IN ('SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED')) = (completed_at IS NOT NULL)),
    UNIQUE (common_run_id, input_source_id)     -- common_snapshot 복합 FK 대상
) STRICT;

CREATE INDEX ix_common_run_parse_run ON common_run (source_parse_run_id);


-- 5. 원본 레코드와 필드 -------------------------------------------------------

-- 파서가 넘긴 원본 레코드 하나 (9.3 source_record, 8.6)
CREATE TABLE source_record (
    source_record_id            TEXT PRIMARY KEY,   -- CommonRecord.common_record_id와 같은 값 (8.6)
    common_run_id               TEXT NOT NULL REFERENCES common_run (common_run_id),
    parsed_record_ref           TEXT NOT NULL,      -- ParsedRecord.parsed_record_id. 파서 발급 참조이며 PK와 분리 (8.2)
    source_parse_target_run_id  TEXT NOT NULL,      -- Evidence parse_target_run 논리 참조
    source_file_ref             TEXT NOT NULL,      -- Evidence file_entry 논리 참조
    parent_record_id            TEXT,               -- 같은 실행 안의 부모 레코드
    element_index               INTEGER
                                CHECK (element_index IS NULL OR element_index >= 0),
    platform                    TEXT NOT NULL
                                CHECK (platform IN ('aircraft', 'android', 'ios')),
    record_kind                 TEXT NOT NULL,
    locator_schema_version      TEXT NOT NULL,
    record_locator              TEXT NOT NULL
                                CHECK (json_valid(record_locator) AND json_type(record_locator) = 'object'),
    record_identity_key         TEXT NOT NULL,
    UNIQUE (common_run_id, record_identity_key),    -- 9.6
    UNIQUE (common_run_id, parsed_record_ref),      -- 부모 parsed_record_ref 조회용 (8.6 source.parent_ref)
    UNIQUE (common_run_id, source_record_id),       -- 같은 실행 안 참조를 강제하는 복합 FK 대상
    FOREIGN KEY (common_run_id, parent_record_id)
        REFERENCES source_record (common_run_id, source_record_id),
    CHECK (parent_record_id IS NULL OR parent_record_id <> source_record_id)
) STRICT;

CREATE INDEX ix_source_record_file   ON source_record (source_file_ref);
CREATE INDEX ix_source_record_parent ON source_record (parent_record_id);

-- 원본 필드 하나 (9.3 source_field, 8.3, 8.6)
-- raw_payload에는 ParsedRecord fields[].value를 value_encoding 형식 그대로 담는다.
-- value_state가 null, absent, unreadable이면 raw_payload는 NULL이고 상태로 구분한다(8.3).
CREATE TABLE source_field (
    source_field_id     TEXT PRIMARY KEY,
    source_record_id    TEXT NOT NULL REFERENCES source_record (source_record_id),
    parsed_field_ref    TEXT NOT NULL,          -- ParsedRecord fields[].field_id
    field_path          TEXT NOT NULL,          -- 정확한 원본 경로
    occurrence          INTEGER NOT NULL
                        CHECK (occurrence >= 0),    -- 0-based 여부는 계약 확정 필요 (8.6)
    origin              TEXT,
    source_path         TEXT,
    source_context      TEXT                    -- 원본 unit, time basis, frame, direction, role (8.6)
                        CHECK (source_context IS NULL OR (json_valid(source_context) AND json_type(source_context) = 'object')),
    declared_type       TEXT NOT NULL,          -- fields[].data_type 원문. 강제 형 변환 금지
    value_state         TEXT NOT NULL
                        CHECK (value_state IN ('present', 'null', 'absent', 'unreadable')),
    value_encoding      TEXT,
    raw_payload         TEXT,
    field_locator       TEXT
                        CHECK (field_locator IS NULL OR (json_valid(field_locator) AND json_type(field_locator) = 'object')),
    field_identity_key  TEXT NOT NULL,
    UNIQUE (source_record_id, field_identity_key),  -- 9.6
    UNIQUE (source_record_id, parsed_field_ref),
    UNIQUE (source_record_id, source_field_id),     -- common_diagnostic 복합 FK 대상
    CHECK ((value_state = 'present') = (raw_payload IS NOT NULL)),
    CHECK (raw_payload IS NULL OR value_encoding IS NOT NULL)
) STRICT;


-- 6. 진단 ---------------------------------------------------------------------

-- 매핑·정규화·적재 단계에서 새로 발생한 진단 (9.3 common_diagnostic, 7.6)
-- 파서 진단의 기준 행은 Evidence parse_diagnostic이다. 화면 조회용으로 복제하면
-- source_parse_diagnostic_ref를 함께 저장한다.
CREATE TABLE common_diagnostic (
    diagnostic_id               TEXT PRIMARY KEY,   -- 공통 오류 객체의 error_id (7.6.5)
    common_run_id               TEXT NOT NULL REFERENCES common_run (common_run_id),
    source_record_id            TEXT,
    source_field_id             TEXT,
    processing_stage            TEXT NOT NULL,      -- mapping, normalization, ingest (9.3). 그 외 단계는 파서 진단 복제만 허용
    module                      TEXT NOT NULL,
    severity                    TEXT NOT NULL,      -- 값 목록 미확정 (7.6.1)
    diagnostic_code             TEXT NOT NULL       -- 영역_원인 형식, 영문 대문자와 밑줄 (7.6.2)
                                CHECK (diagnostic_code GLOB '[A-Z]*_[A-Z]*'
                                       AND NOT diagnostic_code GLOB '*[^A-Z_]*'
                                       AND NOT diagnostic_code GLOB '*_'
                                       AND NOT diagnostic_code GLOB '*__*'),
    scope                       TEXT
                                CHECK (scope IS NULL OR scope IN ('field', 'record', 'target', 'run', 'system')),
    retryable                   INTEGER
                                CHECK (retryable IS NULL OR retryable IN (0, 1)),
    message                     TEXT NOT NULL,
    detail                      TEXT NOT NULL DEFAULT '{}'   -- 정보가 없어도 {} (7.6.1)
                                CHECK (json_valid(detail) AND json_type(detail) = 'object'),
    locator                     TEXT
                                CHECK (locator IS NULL OR (json_valid(locator) AND json_type(locator) = 'object')),
    occurred_at                 TEXT NOT NULL
                                CHECK ((occurred_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                  AND NOT occurred_at GLOB '*[^0-9TZ:.-]*'
                                  AND strftime('%Y-%m-%dT%H:%M:%S', occurred_at) IS substr(occurred_at, 1, 19)
                                  AND substr(occurred_at, 12, 2) <= '23')),
    source_parse_diagnostic_ref TEXT,               -- Evidence parse_diagnostic 논리 참조
    FOREIGN KEY (common_run_id, source_record_id)
        REFERENCES source_record (common_run_id, source_record_id),
    FOREIGN KEY (source_record_id, source_field_id)
        REFERENCES source_field (source_record_id, source_field_id),
    CHECK (source_field_id IS NULL OR source_record_id IS NOT NULL),
    CHECK (processing_stage IN ('mapping', 'normalization', 'ingest') OR source_parse_diagnostic_ref IS NOT NULL)
) STRICT;

CREATE INDEX ix_common_diagnostic_run    ON common_diagnostic (common_run_id);
CREATE INDEX ix_common_diagnostic_record ON common_diagnostic (source_record_id);


-- 7. 매핑 판단 ----------------------------------------------------------------

-- 필드별 매핑 판단 (9.3 mapping_result, 8.4, 9.6 NULL)
-- mapped: selected_key_id와 mapping_rule_id 필수
-- unmapped, held: selected_key_id NULL, reason_code 필수
-- error: selected_key_id NULL, diagnostic_id 필수
CREATE TABLE mapping_result (
    mapping_result_id   TEXT PRIMARY KEY,
    source_field_id     TEXT NOT NULL REFERENCES source_field (source_field_id),
    mapping_ruleset_id  TEXT NOT NULL REFERENCES mapping_ruleset (mapping_ruleset_id),
    mapping_rule_id     TEXT,
    selected_key_id     TEXT REFERENCES key_definition (key_definition_id),
    mapping_status      TEXT NOT NULL
                        CHECK (mapping_status IN ('mapped', 'unmapped', 'held', 'error')),
    reason_code         TEXT,
    diagnostic_id       TEXT REFERENCES common_diagnostic (diagnostic_id),
    evaluated_at        TEXT NOT NULL
                        CHECK ((evaluated_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                  AND NOT evaluated_at GLOB '*[^0-9TZ:.-]*'
                                  AND strftime('%Y-%m-%dT%H:%M:%S', evaluated_at) IS substr(evaluated_at, 1, 19)
                                  AND substr(evaluated_at, 12, 2) <= '23')),
    UNIQUE (source_field_id, mapping_ruleset_id),   -- 9.6 decision key
    UNIQUE (mapping_result_id, selected_key_id),    -- common_observation 복합 FK 대상
    -- 규칙은 같은 규칙 묶음에 속해야 한다.
    FOREIGN KEY (mapping_ruleset_id, mapping_rule_id)
        REFERENCES mapping_rule (mapping_ruleset_id, mapping_rule_id),
    -- 선택한 키는 규칙이 가리키는 키와 같아야 한다.
    FOREIGN KEY (mapping_rule_id, selected_key_id)
        REFERENCES mapping_rule (mapping_rule_id, key_definition_id),
    CHECK ((mapping_status = 'mapped') = (selected_key_id IS NOT NULL)),
    CHECK (mapping_status <> 'mapped' OR mapping_rule_id IS NOT NULL),
    CHECK (mapping_status NOT IN ('unmapped', 'held') OR reason_code IS NOT NULL),
    CHECK (mapping_status <> 'error' OR diagnostic_id IS NOT NULL)
) STRICT;

CREATE INDEX ix_mapping_result_key ON mapping_result (selected_key_id);

-- 보류된 판단의 후보 키 (9.3 mapping_candidate)
CREATE TABLE mapping_candidate (
    mapping_result_id   TEXT NOT NULL REFERENCES mapping_result (mapping_result_id),
    key_definition_id   TEXT NOT NULL REFERENCES key_definition (key_definition_id),
    rank                INTEGER NOT NULL,
    reason              TEXT,
    PRIMARY KEY (mapping_result_id, key_definition_id),
    UNIQUE (mapping_result_id, rank)
) STRICT;


-- 8. 공통 관측과 정규화 결과 --------------------------------------------------

-- mapped 판단에서 만든 분석 가능 관측 (9.3 common_observation, 8.6)
-- 복합 FK로 mapped 판단에만 연결되고 key_definition_id가 선택 키와 같도록 강제한다.
CREATE TABLE common_observation (
    observation_id      TEXT PRIMARY KEY,
    mapping_result_id   TEXT NOT NULL UNIQUE,
    key_definition_id   TEXT NOT NULL,
    observation_role    TEXT,                   -- measured, setting, request, response 등. 값 목록 미확정
    observation_context TEXT                    -- source_field.source_context 중 분석에 필요한 값
                        CHECK (observation_context IS NULL OR (json_valid(observation_context) AND json_type(observation_context) = 'object')),
    source_unit         TEXT,
    time_basis          TEXT,
    coordinate_frame    TEXT,
    FOREIGN KEY (mapping_result_id, key_definition_id)
        REFERENCES mapping_result (mapping_result_id, selected_key_id)
) STRICT;

CREATE INDEX ix_common_observation_key ON common_observation (key_definition_id);

-- 규칙 버전별 정규화 결과 (9.3 normalization_result, 8.7)
-- not_eligible은 행을 만들지 않으므로 상태 목록에서 뺐다(8.7).
-- succeeded일 때만 normalized_payload가 있다.
CREATE TABLE normalization_result (
    normalization_result_id   TEXT PRIMARY KEY,
    observation_id            TEXT NOT NULL REFERENCES common_observation (observation_id),
    normalization_ruleset_id  TEXT NOT NULL REFERENCES normalization_ruleset (normalization_ruleset_id),
    normalization_rule_id     TEXT,
    normalization_status      TEXT NOT NULL
                              CHECK (normalization_status IN ('pending', 'succeeded', 'skipped_null',
                                                              'not_required', 'held', 'error')),
    value_encoding            TEXT,
    normalized_payload        TEXT,
    normalized_unit           TEXT,
    time_basis                TEXT,
    coordinate_frame          TEXT,
    reason_code               TEXT,             -- held 사유 (9.6 NULL 정책)
    diagnostic_id             TEXT REFERENCES common_diagnostic (diagnostic_id),
    evaluated_at              TEXT                -- pending이면 NULL 가능
                              CHECK (evaluated_at IS NULL OR (evaluated_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                  AND NOT evaluated_at GLOB '*[^0-9TZ:.-]*'
                                  AND strftime('%Y-%m-%dT%H:%M:%S', evaluated_at) IS substr(evaluated_at, 1, 19)
                                  AND substr(evaluated_at, 12, 2) <= '23')),
    UNIQUE (observation_id, normalization_ruleset_id),  -- 9.6 result key
    UNIQUE (observation_id, normalization_result_id),   -- snapshot_observation 복합 FK 대상
    FOREIGN KEY (normalization_ruleset_id, normalization_rule_id)
        REFERENCES normalization_rule (normalization_ruleset_id, normalization_rule_id),
    CHECK ((normalization_status = 'succeeded') = (normalized_payload IS NOT NULL)),
    CHECK (normalized_payload IS NULL OR value_encoding IS NOT NULL),
    CHECK (normalization_status <> 'succeeded' OR normalization_rule_id IS NOT NULL),
    CHECK (normalization_status <> 'held' OR reason_code IS NOT NULL),
    CHECK (normalization_status <> 'error' OR diagnostic_id IS NOT NULL),
    CHECK (normalization_status = 'pending' OR evaluated_at IS NOT NULL)
) STRICT;


-- 9. 분석 입력 고정 -----------------------------------------------------------

-- 한 Common 실행의 분석 입력 고정 (9.3 common_snapshot, 10.1)
-- input_source_id는 common_run의 값과 같아야 한다(9.4 계보 조건). 복합 FK로 강제한다.
CREATE TABLE common_snapshot (
    common_snapshot_id      TEXT PRIMARY KEY,
    common_run_id           TEXT NOT NULL,
    input_source_id         TEXT NOT NULL,      -- Evidence input_source 논리 참조
    evidence_snapshot_ref   TEXT,               -- Evidence evidence_snapshot 논리 참조
    schema_version          TEXT NOT NULL,
    manifest_hash           TEXT,
    snapshot_status         TEXT NOT NULL,      -- SEALED 외 값 미확정 (10.1)
    created_at              TEXT NOT NULL
                            CHECK ((created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                  AND NOT created_at GLOB '*[^0-9TZ:.-]*'
                                  AND strftime('%Y-%m-%dT%H:%M:%S', created_at) IS substr(created_at, 1, 19)
                                  AND substr(created_at, 12, 2) <= '23')),
    sealed_at               TEXT
                            CHECK (sealed_at IS NULL OR (sealed_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*Z'
                                  AND NOT sealed_at GLOB '*[^0-9TZ:.-]*'
                                  AND strftime('%Y-%m-%dT%H:%M:%S', sealed_at) IS substr(sealed_at, 1, 19)
                                  AND substr(sealed_at, 12, 2) <= '23')),
    FOREIGN KEY (common_run_id, input_source_id)
        REFERENCES common_run (common_run_id, input_source_id),
    CHECK ((snapshot_status = 'SEALED') = (sealed_at IS NOT NULL)),
    CHECK (snapshot_status <> 'SEALED'
           OR (manifest_hash IS NOT NULL AND evidence_snapshot_ref IS NOT NULL))
) STRICT;

CREATE INDEX ix_common_snapshot_run ON common_snapshot (common_run_id);

-- snapshot에 넣은 관측과 정규화 결과 (9.3 snapshot_observation)
-- 정규화가 불필요하거나 불가능하면 normalization_result_id는 NULL이다(9.6).
CREATE TABLE snapshot_observation (
    common_snapshot_id      TEXT NOT NULL REFERENCES common_snapshot (common_snapshot_id),
    observation_id          TEXT NOT NULL REFERENCES common_observation (observation_id),
    normalization_result_id TEXT,
    selection_status        TEXT NOT NULL,      -- 값 목록 미확정
    PRIMARY KEY (common_snapshot_id, observation_id),
    -- 정규화 결과는 같은 관측의 결과여야 한다.
    FOREIGN KEY (observation_id, normalization_result_id)
        REFERENCES normalization_result (observation_id, normalization_result_id)
) STRICT;

CREATE INDEX ix_snapshot_observation_observation ON snapshot_observation (observation_id);


-- 10. 트리거 ------------------------------------------------------------------

-- 10.1 append-only (5.4: 성공한 원본·매핑·정규화 결과는 append-only로 보존)

-- common_run은 상태 projection 열(run_status, started_at, completed_at)만 갱신한다(2.1).
CREATE TRIGGER trg_common_run_identity_no_update
BEFORE UPDATE OF common_run_id, input_source_id, source_parse_run_id, mapping_ruleset_id,
                 normalization_ruleset_id, parser_ruleset_version, common_schema_version,
                 config_hash, idempotency_key, created_at
ON common_run
BEGIN
    SELECT RAISE(ABORT, 'common_run identity columns cannot be changed');
END;

-- 종료 상태(SUCCEEDED, PARTIAL, FAILED, CANCELLED)가 된 실행 행은 바꾸지 않는다(5.4: 실패·취소된 실행 행을 성공으로 덮어쓰지 않는다).
CREATE TRIGGER trg_common_run_terminal_no_update
BEFORE UPDATE ON common_run
WHEN OLD.run_status IN ('SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED')
BEGIN
    SELECT RAISE(ABORT, 'common_run in a terminal state cannot be changed');
END;

CREATE TRIGGER trg_common_run_no_delete
BEFORE DELETE ON common_run
BEGIN
    SELECT RAISE(ABORT, 'common_run is append-only');
END;

CREATE TRIGGER trg_source_record_no_update
BEFORE UPDATE ON source_record
BEGIN
    SELECT RAISE(ABORT, 'source_record is append-only');
END;

CREATE TRIGGER trg_source_record_no_delete
BEFORE DELETE ON source_record
BEGIN
    SELECT RAISE(ABORT, 'source_record is append-only');
END;

CREATE TRIGGER trg_source_field_no_update
BEFORE UPDATE ON source_field
BEGIN
    SELECT RAISE(ABORT, 'source_field is append-only');
END;

CREATE TRIGGER trg_source_field_no_delete
BEFORE DELETE ON source_field
BEGIN
    SELECT RAISE(ABORT, 'source_field is append-only');
END;

CREATE TRIGGER trg_common_diagnostic_no_update
BEFORE UPDATE ON common_diagnostic
BEGIN
    SELECT RAISE(ABORT, 'common_diagnostic is append-only');
END;

CREATE TRIGGER trg_common_diagnostic_no_delete
BEFORE DELETE ON common_diagnostic
BEGIN
    SELECT RAISE(ABORT, 'common_diagnostic is append-only');
END;

CREATE TRIGGER trg_mapping_result_no_update
BEFORE UPDATE ON mapping_result
BEGIN
    SELECT RAISE(ABORT, 'mapping_result is append-only');
END;

CREATE TRIGGER trg_mapping_result_no_delete
BEFORE DELETE ON mapping_result
BEGIN
    SELECT RAISE(ABORT, 'mapping_result is append-only');
END;

CREATE TRIGGER trg_mapping_candidate_no_update
BEFORE UPDATE ON mapping_candidate
BEGIN
    SELECT RAISE(ABORT, 'mapping_candidate is append-only');
END;

CREATE TRIGGER trg_mapping_candidate_no_delete
BEFORE DELETE ON mapping_candidate
BEGIN
    SELECT RAISE(ABORT, 'mapping_candidate is append-only');
END;

CREATE TRIGGER trg_common_observation_no_update
BEFORE UPDATE ON common_observation
BEGIN
    SELECT RAISE(ABORT, 'common_observation is append-only');
END;

CREATE TRIGGER trg_common_observation_no_delete
BEFORE DELETE ON common_observation
BEGIN
    SELECT RAISE(ABORT, 'common_observation is append-only');
END;

-- 정규화 결과는 pending 행만 갱신할 수 있고, 대상 관측과 규칙 묶음은 바꾸지 않는다(8.7 pending: 아직 미실행).
CREATE TRIGGER trg_normalization_result_update_pending_only
BEFORE UPDATE ON normalization_result
WHEN OLD.normalization_status <> 'pending'
  OR NEW.normalization_result_id  IS NOT OLD.normalization_result_id
  OR NEW.observation_id           IS NOT OLD.observation_id
  OR NEW.normalization_ruleset_id IS NOT OLD.normalization_ruleset_id
BEGIN
    SELECT RAISE(ABORT, 'normalization_result can be updated only from pending');
END;

CREATE TRIGGER trg_normalization_result_no_delete
BEFORE DELETE ON normalization_result
BEGIN
    SELECT RAISE(ABORT, 'normalization_result is append-only');
END;

-- 10.2 후보 키는 held 판단에만 둔다(9.3 mapping_candidate: 보류 후보).
CREATE TRIGGER trg_mapping_candidate_held_only
BEFORE INSERT ON mapping_candidate
WHEN (SELECT mapping_status FROM mapping_result
      WHERE mapping_result_id = NEW.mapping_result_id) IS NOT 'held'
BEGIN
    SELECT RAISE(ABORT, 'mapping_candidate requires a held mapping_result');
END;

-- 10.3 SEALED snapshot은 바꾸지 않는다(10.1).
CREATE TRIGGER trg_common_snapshot_sealed_no_update
BEFORE UPDATE ON common_snapshot
WHEN OLD.snapshot_status = 'SEALED'
BEGIN
    SELECT RAISE(ABORT, 'sealed common_snapshot cannot be changed');
END;

CREATE TRIGGER trg_common_snapshot_no_delete
BEFORE DELETE ON common_snapshot
BEGIN
    SELECT RAISE(ABORT, 'common_snapshot is append-only');
END;

CREATE TRIGGER trg_snapshot_observation_sealed_no_insert
BEFORE INSERT ON snapshot_observation
WHEN (SELECT snapshot_status FROM common_snapshot
      WHERE common_snapshot_id = NEW.common_snapshot_id) = 'SEALED'
BEGIN
    SELECT RAISE(ABORT, 'sealed common_snapshot cannot be changed');
END;

CREATE TRIGGER trg_snapshot_observation_sealed_no_update
BEFORE UPDATE ON snapshot_observation
WHEN (SELECT snapshot_status FROM common_snapshot
      WHERE common_snapshot_id = OLD.common_snapshot_id) = 'SEALED'
BEGIN
    SELECT RAISE(ABORT, 'sealed common_snapshot cannot be changed');
END;

CREATE TRIGGER trg_snapshot_observation_sealed_no_delete
BEFORE DELETE ON snapshot_observation
WHEN (SELECT snapshot_status FROM common_snapshot
      WHERE common_snapshot_id = OLD.common_snapshot_id) = 'SEALED'
BEGIN
    SELECT RAISE(ABORT, 'sealed common_snapshot cannot be changed');
END;

-- 10.4 snapshot에 넣는 관측은 snapshot과 같은 common_run에서 나와야 한다.
-- 경로: common_observation → mapping_result → source_field → source_record → common_run
CREATE TRIGGER trg_snapshot_observation_same_run
BEFORE INSERT ON snapshot_observation
WHEN (SELECT r.common_run_id
      FROM common_observation o
      JOIN mapping_result m ON m.mapping_result_id = o.mapping_result_id
      JOIN source_field   f ON f.source_field_id   = m.source_field_id
      JOIN source_record  r ON r.source_record_id  = f.source_record_id
      WHERE o.observation_id = NEW.observation_id)
     IS NOT
     (SELECT common_run_id FROM common_snapshot
      WHERE common_snapshot_id = NEW.common_snapshot_id)
BEGIN
    SELECT RAISE(ABORT, 'observation does not belong to the snapshot common_run');
END;

-- 10.5 실행 상태 전이 (5.3)
-- QUEUED → RUNNING → SUCCEEDED / PARTIAL / FAILED / CANCEL_REQUESTED → CANCELLED
-- QUEUED에서 CANCEL_REQUESTED, CANCELLED, FAILED로 가는 전이는 시작 전 취소·실패를 위해 허용한다(계약 승인 시 확정).
CREATE TRIGGER trg_common_run_transition
BEFORE UPDATE OF run_status ON common_run
WHEN NEW.run_status IS NOT OLD.run_status AND NOT (
       (OLD.run_status = 'QUEUED'           AND NEW.run_status IN ('RUNNING', 'CANCEL_REQUESTED', 'CANCELLED', 'FAILED'))
    OR (OLD.run_status = 'RUNNING'          AND NEW.run_status IN ('SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCEL_REQUESTED'))
    OR (OLD.run_status = 'CANCEL_REQUESTED' AND NEW.run_status IN ('CANCELLED')))
BEGIN
    SELECT RAISE(ABORT, 'illegal run_status transition');
END;

-- 10.6 종료된 실행에는 결과를 더하지 않는다 (5.4)
CREATE TRIGGER trg_source_record_run_open
BEFORE INSERT ON source_record
WHEN (SELECT run_status FROM common_run WHERE common_run_id = NEW.common_run_id)
     IN ('SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED')
BEGIN
    SELECT RAISE(ABORT, 'common_run is in a terminal state');
END;

CREATE TRIGGER trg_common_diagnostic_run_open
BEFORE INSERT ON common_diagnostic
WHEN (SELECT run_status FROM common_run WHERE common_run_id = NEW.common_run_id)
     IN ('SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED')
BEGIN
    SELECT RAISE(ABORT, 'common_run is in a terminal state');
END;

CREATE TRIGGER trg_source_field_run_open
BEFORE INSERT ON source_field
WHEN (SELECT r.run_status FROM source_record sr
      JOIN common_run r ON r.common_run_id = sr.common_run_id
      WHERE sr.source_record_id = NEW.source_record_id)
     IN ('SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED')
BEGIN
    SELECT RAISE(ABORT, 'common_run is in a terminal state');
END;

CREATE TRIGGER trg_mapping_candidate_run_open
BEFORE INSERT ON mapping_candidate
WHEN (SELECT r.run_status FROM mapping_result m
      JOIN source_field f ON f.source_field_id = m.source_field_id
      JOIN source_record sr ON sr.source_record_id = f.source_record_id
      JOIN common_run r ON r.common_run_id = sr.common_run_id
      WHERE m.mapping_result_id = NEW.mapping_result_id)
     IN ('SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED')
BEGIN
    SELECT RAISE(ABORT, 'common_run is in a terminal state');
END;

CREATE TRIGGER trg_common_observation_run_open
BEFORE INSERT ON common_observation
WHEN (SELECT r.run_status FROM mapping_result m
      JOIN source_field f ON f.source_field_id = m.source_field_id
      JOIN source_record sr ON sr.source_record_id = f.source_record_id
      JOIN common_run r ON r.common_run_id = sr.common_run_id
      WHERE m.mapping_result_id = NEW.mapping_result_id)
     IN ('SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED')
BEGIN
    SELECT RAISE(ABORT, 'common_run is in a terminal state');
END;

-- 10.7 원본 레코드의 부모는 먼저 적재돼 있어야 한다 (8.6 source.parent_ref)
-- 한 문장으로 서로를 부모로 넣는 순환을 막는다. 레코드는 append-only라 이후에도 순환이 생기지 않는다.
CREATE TRIGGER trg_source_record_parent_first
BEFORE INSERT ON source_record
WHEN NEW.parent_record_id IS NOT NULL
 AND NOT EXISTS (SELECT 1 FROM source_record
                 WHERE source_record_id = NEW.parent_record_id AND common_run_id = NEW.common_run_id)
BEGIN
    SELECT RAISE(ABORT, 'parent source_record must be inserted before its child in the same common_run');
END;

-- 10.8 매핑 판단의 표 사이 정합성 (8.4, 5.4)
CREATE TRIGGER trg_mapping_result_consistency
BEFORE INSERT ON mapping_result
BEGIN
    -- 실행이 정한 매핑 규칙 묶음만 쓴다(5.4: 규칙 버전이 바뀌면 새 common_run).
    SELECT RAISE(ABORT, 'mapping_ruleset_id differs from common_run.mapping_ruleset_id')
    WHERE NEW.mapping_ruleset_id IS NOT
          (SELECT r.mapping_ruleset_id FROM source_field f
           JOIN source_record sr ON sr.source_record_id = f.source_record_id
           JOIN common_run r ON r.common_run_id = sr.common_run_id
           WHERE f.source_field_id = NEW.source_field_id);
    -- 종료된 실행에는 판단을 더하지 않는다(5.4).
    SELECT RAISE(ABORT, 'common_run is in a terminal state')
    WHERE (SELECT r.run_status FROM source_field f
           JOIN source_record sr ON sr.source_record_id = f.source_record_id
           JOIN common_run r ON r.common_run_id = sr.common_run_id
           WHERE f.source_field_id = NEW.source_field_id) IN ('SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED');
    -- 읽기 실패 필드는 mapped가 될 수 없다(8.4 7단계: 읽기 실패는 error).
    SELECT RAISE(ABORT, 'unreadable field cannot be mapped')
    WHERE NEW.mapping_status = 'mapped'
      AND (SELECT value_state FROM source_field WHERE source_field_id = NEW.source_field_id) = 'unreadable';
    -- 규칙의 platform, record_kind, field_path가 필드와 같아야 한다(8.4 1단계).
    SELECT RAISE(ABORT, 'mapping_rule does not match platform/record_kind/field_path')
    WHERE NEW.mapping_rule_id IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM mapping_rule mr, source_field f, source_record sr
                      WHERE mr.mapping_rule_id = NEW.mapping_rule_id
                        AND f.source_field_id = NEW.source_field_id
                        AND sr.source_record_id = f.source_record_id
                        AND mr.platform = sr.platform AND mr.record_kind = sr.record_kind
                        AND mr.field_path = f.field_path);
    -- 매핑은 공통 키를 고른다(8.4 4단계).
    SELECT RAISE(ABORT, 'selected key must be a common key')
    WHERE NEW.selected_key_id IS NOT NULL
      AND (SELECT key_type FROM key_definition WHERE key_definition_id = NEW.selected_key_id) IS NOT 'common';
    -- error 판단의 진단은 같은 필드에 대한 것이고 범위와 원본 위치가 있어야 한다(8.4 error).
    SELECT RAISE(ABORT, 'diagnostic must describe this field and carry scope and locator')
    WHERE NEW.diagnostic_id IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM common_diagnostic d
                      WHERE d.diagnostic_id = NEW.diagnostic_id
                        AND d.source_field_id = NEW.source_field_id
                        AND d.scope IS NOT NULL AND d.locator IS NOT NULL);
END;

CREATE TRIGGER trg_mapping_rule_common_key
BEFORE INSERT ON mapping_rule
WHEN (SELECT key_type FROM key_definition WHERE key_definition_id = NEW.key_definition_id) IS NOT 'common'
BEGIN
    SELECT RAISE(ABORT, 'mapping_rule must target a common key');
END;

-- 10.9 정규화 결과의 표 사이 정합성 (8.3, 8.7)
CREATE TRIGGER trg_normalization_result_consistency_ins
BEFORE INSERT ON normalization_result
BEGIN
    -- 정규화 규칙의 키는 관측의 키와 같아야 한다.
    SELECT RAISE(ABORT, 'normalization_rule key differs from observation key')
    WHERE NEW.normalization_rule_id IS NOT NULL
      AND (SELECT key_definition_id FROM normalization_rule WHERE normalization_rule_id = NEW.normalization_rule_id)
          IS NOT (SELECT key_definition_id FROM common_observation WHERE observation_id = NEW.observation_id);
    -- skipped_null은 명시적 NULL, succeeded는 실제 값이 있을 때만(8.3, 8.7).
    SELECT RAISE(ABORT, 'normalization_status inconsistent with source value_state')
    FROM (SELECT f.value_state FROM common_observation o
          JOIN mapping_result m ON m.mapping_result_id = o.mapping_result_id
          JOIN source_field f ON f.source_field_id = m.source_field_id
          WHERE o.observation_id = NEW.observation_id) AS v
    WHERE (NEW.normalization_status = 'skipped_null' AND v.value_state IS NOT 'null')
       OR (NEW.normalization_status = 'succeeded' AND v.value_state IS NOT 'present');
    -- 진단은 같은 실행의 것이어야 한다.
    SELECT RAISE(ABORT, 'diagnostic must belong to the observation common_run')
    WHERE NEW.diagnostic_id IS NOT NULL
      AND (SELECT common_run_id FROM common_diagnostic WHERE diagnostic_id = NEW.diagnostic_id) IS NOT
          (SELECT sr.common_run_id FROM common_observation o
           JOIN mapping_result m ON m.mapping_result_id = o.mapping_result_id
           JOIN source_field f ON f.source_field_id = m.source_field_id
           JOIN source_record sr ON sr.source_record_id = f.source_record_id
           WHERE o.observation_id = NEW.observation_id);
    -- 종료된 실행에는 결과를 더하지 않는다(5.4).
    SELECT RAISE(ABORT, 'common_run is in a terminal state')
    WHERE (SELECT r.run_status FROM common_observation o
           JOIN mapping_result m ON m.mapping_result_id = o.mapping_result_id
           JOIN source_field f ON f.source_field_id = m.source_field_id
           JOIN source_record sr ON sr.source_record_id = f.source_record_id
           JOIN common_run r ON r.common_run_id = sr.common_run_id
           WHERE o.observation_id = NEW.observation_id) IN ('SUCCEEDED', 'PARTIAL', 'FAILED', 'CANCELLED');
END;

CREATE TRIGGER trg_normalization_result_consistency_upd
BEFORE UPDATE ON normalization_result
BEGIN
    SELECT RAISE(ABORT, 'normalization_rule key differs from observation key')
    WHERE NEW.normalization_rule_id IS NOT NULL
      AND (SELECT key_definition_id FROM normalization_rule WHERE normalization_rule_id = NEW.normalization_rule_id)
          IS NOT (SELECT key_definition_id FROM common_observation WHERE observation_id = NEW.observation_id);
    SELECT RAISE(ABORT, 'normalization_status inconsistent with source value_state')
    FROM (SELECT f.value_state FROM common_observation o
          JOIN mapping_result m ON m.mapping_result_id = o.mapping_result_id
          JOIN source_field f ON f.source_field_id = m.source_field_id
          WHERE o.observation_id = NEW.observation_id) AS v
    WHERE (NEW.normalization_status = 'skipped_null' AND v.value_state IS NOT 'null')
       OR (NEW.normalization_status = 'succeeded' AND v.value_state IS NOT 'present');
END;

-- 10.10 snapshot 고정 보강 (9.4, 10.1)
-- snapshot에 담긴 관측의 키는 바꾸지 않는다. 옮기려면 삭제 후 추가해야 하고, 추가는 10.3·10.4 트리거가 검사한다.
CREATE TRIGGER trg_snapshot_observation_keys_no_update
BEFORE UPDATE OF common_snapshot_id, observation_id ON snapshot_observation
WHEN NEW.common_snapshot_id IS NOT OLD.common_snapshot_id OR NEW.observation_id IS NOT OLD.observation_id
BEGIN
    SELECT RAISE(ABORT, 'snapshot_observation keys cannot be changed');
END;

-- snapshot의 실행과 입력은 만들 때 정해진다.
CREATE TRIGGER trg_common_snapshot_lineage_no_update
BEFORE UPDATE OF common_run_id, input_source_id ON common_snapshot
WHEN NEW.common_run_id IS NOT OLD.common_run_id OR NEW.input_source_id IS NOT OLD.input_source_id
BEGIN
    SELECT RAISE(ABORT, 'common_snapshot lineage cannot be changed');
END;

-- 실행 전(pending) 정규화 결과를 담은 채로 봉인하지 않는다.
CREATE TRIGGER trg_common_snapshot_seal_no_pending
BEFORE UPDATE OF snapshot_status ON common_snapshot
WHEN NEW.snapshot_status = 'SEALED'
 AND EXISTS (SELECT 1 FROM snapshot_observation so
             JOIN normalization_result n ON n.normalization_result_id = so.normalization_result_id
             WHERE so.common_snapshot_id = NEW.common_snapshot_id AND n.normalization_status = 'pending')
BEGIN
    SELECT RAISE(ABORT, 'cannot seal a snapshot that selects a pending normalization_result');
END;

-- 10.11 규칙과 키 사전은 한 번 기록하면 바꾸지 않는다 (8.7: 변환 규칙과 버전을 저장)
-- 규칙 묶음의 status는 바꿀 수 있고, 게시(published_at)된 묶음의 식별 열은 바꿀 수 없다.
CREATE TRIGGER trg_mapping_rule_no_update
BEFORE UPDATE ON mapping_rule
BEGIN
    SELECT RAISE(ABORT, 'mapping_rule is immutable');
END;

CREATE TRIGGER trg_mapping_rule_no_delete
BEFORE DELETE ON mapping_rule
BEGIN
    SELECT RAISE(ABORT, 'mapping_rule is immutable');
END;

CREATE TRIGGER trg_normalization_rule_no_update
BEFORE UPDATE ON normalization_rule
BEGIN
    SELECT RAISE(ABORT, 'normalization_rule is immutable');
END;

CREATE TRIGGER trg_normalization_rule_no_delete
BEFORE DELETE ON normalization_rule
BEGIN
    SELECT RAISE(ABORT, 'normalization_rule is immutable');
END;

CREATE TRIGGER trg_key_definition_no_update
BEFORE UPDATE ON key_definition
BEGIN
    SELECT RAISE(ABORT, 'key_definition is immutable');
END;

CREATE TRIGGER trg_key_definition_no_delete
BEFORE DELETE ON key_definition
BEGIN
    SELECT RAISE(ABORT, 'key_definition is immutable');
END;

CREATE TRIGGER trg_mapping_ruleset_published_no_update
BEFORE UPDATE OF mapping_ruleset_id, name, version, content_hash, published_at ON mapping_ruleset
WHEN OLD.published_at IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'published mapping_ruleset cannot be changed');
END;

CREATE TRIGGER trg_normalization_ruleset_published_no_update
BEFORE UPDATE OF normalization_ruleset_id, name, version, content_hash, published_at ON normalization_ruleset
WHEN OLD.published_at IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'published normalization_ruleset cannot be changed');
END;
