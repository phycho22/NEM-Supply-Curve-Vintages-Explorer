PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_meta (
    meta_key TEXT PRIMARY KEY,
    meta_value TEXT NOT NULL
) STRICT;

INSERT OR IGNORE INTO schema_meta (meta_key, meta_value)
VALUES
    ('schema_version', '2'),
    ('application_name', 'NEM Curve Vintage Explorer'),
    ('datetime_convention', 'NEM fixed AEST UTC+10');

CREATE TABLE IF NOT EXISTS build_run (
    build_run_id INTEGER PRIMARY KEY,
    delivery_date TEXT NOT NULL CHECK (
        length(delivery_date) = 10
        AND delivery_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
    ),
    region_id TEXT NOT NULL CHECK (region_id IN ('NSW1', 'QLD1', 'VIC1', 'SA1', 'TAS1')),
    started_at TEXT NOT NULL CHECK (started_at LIKE '%+10:00'),
    finished_at TEXT CHECK (finished_at IS NULL OR finished_at LIKE '%+10:00'),
    status TEXT NOT NULL CHECK (status IN ('RUNNING', 'SUCCESS', 'FAILED')),
    derived_source_start TEXT NOT NULL CHECK (length(derived_source_start) = 10),
    derived_source_end TEXT NOT NULL CHECK (length(derived_source_end) = 10),
    manifest_path TEXT NOT NULL,
    database_path TEXT NOT NULL,
    source_file_count INTEGER NOT NULL DEFAULT 0 CHECK (source_file_count >= 0),
    source_member_count INTEGER NOT NULL DEFAULT 0 CHECK (source_member_count >= 0),
    source_record_count INTEGER NOT NULL DEFAULT 0 CHECK (source_record_count >= 0),
    target_count INTEGER NOT NULL DEFAULT 0 CHECK (target_count >= 0),
    p5_vintage_count INTEGER NOT NULL DEFAULT 0 CHECK (p5_vintage_count >= 0),
    p30_vintage_count INTEGER NOT NULL DEFAULT 0 CHECK (p30_vintage_count >= 0),
    native_point_count INTEGER NOT NULL DEFAULT 0 CHECK (native_point_count >= 0),
    as_of_state_count INTEGER NOT NULL DEFAULT 0 CHECK (as_of_state_count >= 0),
    composite_available_count INTEGER NOT NULL DEFAULT 0 CHECK (composite_available_count >= 0),
    warning_count INTEGER NOT NULL DEFAULT 0 CHECK (warning_count >= 0),
    rejection_count INTEGER NOT NULL DEFAULT 0 CHECK (rejection_count >= 0),
    fusion_failure_count INTEGER NOT NULL DEFAULT 0 CHECK (fusion_failure_count >= 0),
    summary TEXT NOT NULL DEFAULT '',
    CHECK (derived_source_start <= derived_source_end),
    CHECK (
        (status = 'RUNNING' AND finished_at IS NULL)
        OR (status IN ('SUCCESS', 'FAILED') AND finished_at IS NOT NULL)
    )
) STRICT;

CREATE INDEX IF NOT EXISTS idx_build_run_available_day
ON build_run (status, delivery_date, region_id, finished_at DESC);

CREATE TABLE IF NOT EXISTS source_file (
    source_id INTEGER PRIMARY KEY,
    url TEXT NOT NULL CHECK (length(url) > 0),
    local_path TEXT NOT NULL CHECK (length(local_path) > 0),
    archive_name TEXT NOT NULL CHECK (length(archive_name) > 0),
    member_name TEXT NOT NULL CHECK (length(member_name) > 0),
    product TEXT NOT NULL CHECK (product IN ('P5', 'P30')),
    source_table TEXT NOT NULL CHECK (length(source_table) > 0),
    table_version INTEGER CHECK (table_version IS NULL OR table_version > 0),
    content_length INTEGER CHECK (content_length IS NULL OR content_length >= 0),
    size_bytes INTEGER CHECK (size_bytes IS NULL OR size_bytes >= 0),
    sha256 TEXT NOT NULL CHECK (
        length(sha256) = 64
        AND sha256 NOT GLOB '*[^0-9a-f]*'
    ),
    historical_available_at TEXT CHECK (
        historical_available_at IS NULL OR historical_available_at LIKE '%+10:00'
    ),
    availability_basis TEXT CHECK (
        availability_basis IS NULL
        OR availability_basis IN (
            'PUBLICATION_TIMESTAMP',
            'ARCHIVE_FILENAME_TIMESTAMP',
            'LASTCHANGED_PROXY'
        )
    ),
    retrieved_at TEXT NOT NULL CHECK (retrieved_at LIKE '%+10:00'),
    parser_version TEXT NOT NULL CHECK (length(parser_version) > 0),
    row_count INTEGER NOT NULL DEFAULT 0 CHECK (row_count >= 0),
    UNIQUE (url, member_name),
    UNIQUE (local_path, member_name, sha256),
    CHECK (
        (historical_available_at IS NULL AND availability_basis IS NULL)
        OR (historical_available_at IS NOT NULL AND availability_basis IS NOT NULL)
    )
) STRICT;

CREATE INDEX IF NOT EXISTS idx_source_file_table
ON source_file (product, source_table, historical_available_at);

CREATE INDEX IF NOT EXISTS idx_source_file_checksum
ON source_file (sha256);

CREATE TABLE IF NOT EXISTS build_source_file (
    build_run_id INTEGER NOT NULL REFERENCES build_run(build_run_id) ON DELETE CASCADE,
    source_id INTEGER NOT NULL REFERENCES source_file(source_id) ON DELETE RESTRICT,
    PRIMARY KEY (build_run_id, source_id)
) WITHOUT ROWID, STRICT;

CREATE INDEX IF NOT EXISTS idx_build_source_file_source
ON build_source_file (source_id, build_run_id);

CREATE TABLE IF NOT EXISTS scenario_offset (
    scenario_offset_id INTEGER PRIMARY KEY,
    product TEXT NOT NULL CHECK (product IN ('P5', 'P30')),
    effective_version TEXT NOT NULL CHECK (length(effective_version) > 0),
    effective_from TEXT CHECK (effective_from IS NULL OR effective_from LIKE '%+10:00'),
    effective_to TEXT CHECK (effective_to IS NULL OR effective_to LIKE '%+10:00'),
    scenario_id TEXT NOT NULL CHECK (length(scenario_id) > 0),
    region_id TEXT NOT NULL CHECK (length(region_id) > 0),
    delta_mw REAL NOT NULL,
    source_id INTEGER NOT NULL REFERENCES source_file(source_id) ON DELETE RESTRICT,
    source_member TEXT NOT NULL CHECK (length(source_member) > 0),
    source_row INTEGER NOT NULL CHECK (source_row > 0),
    UNIQUE (product, effective_version, scenario_id, region_id),
    CHECK (effective_to IS NULL OR effective_from IS NULL OR effective_from < effective_to)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_scenario_offset_lookup
ON scenario_offset (product, effective_version, scenario_id, region_id);

CREATE INDEX IF NOT EXISTS idx_scenario_offset_effective
ON scenario_offset (product, effective_from, effective_to);

CREATE INDEX IF NOT EXISTS idx_scenario_offset_source
ON scenario_offset (source_id);

CREATE TABLE IF NOT EXISTS curve_vintage (
    vintage_id INTEGER PRIMARY KEY,
    product TEXT NOT NULL CHECK (product IN ('P5', 'P30')),
    run_id TEXT NOT NULL CHECK (length(run_id) > 0),
    run_timestamp TEXT NOT NULL CHECK (run_timestamp LIKE '%+10:00'),
    available_at TEXT NOT NULL CHECK (available_at LIKE '%+10:00'),
    availability_basis TEXT NOT NULL CHECK (
        availability_basis IN (
            'PUBLICATION_TIMESTAMP',
            'ARCHIVE_FILENAME_TIMESTAMP',
            'LASTCHANGED_PROXY'
        )
    ),
    target_datetime TEXT NOT NULL CHECK (target_datetime LIKE '%+10:00'),
    region_id TEXT NOT NULL CHECK (region_id IN ('NSW1', 'QLD1', 'VIC1', 'SA1', 'TAS1')),
    intervention INTEGER NOT NULL CHECK (intervention IN (0, 1)),
    base_requirement_mw REAL,
    base_rrp_per_mwh REAL,
    quality_status TEXT NOT NULL CHECK (
        quality_status IN ('VALID', 'SUSPICIOUS', 'INCOMPLETE', 'FAILED')
    ),
    unavailable_reason TEXT,
    timing_warning TEXT,
    base_source_id INTEGER REFERENCES source_file(source_id) ON DELETE RESTRICT,
    sensitivity_source_id INTEGER REFERENCES source_file(source_id) ON DELETE RESTRICT,
    UNIQUE (product, run_id, run_timestamp, target_datetime, region_id, intervention)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_curve_vintage_target_product_available
ON curve_vintage (target_datetime, product, available_at DESC);

CREATE INDEX IF NOT EXISTS idx_curve_vintage_product_run
ON curve_vintage (product, run_id, run_timestamp);

CREATE INDEX IF NOT EXISTS idx_curve_vintage_product_target_available
ON curve_vintage (product, target_datetime, available_at DESC, region_id, intervention);

CREATE INDEX IF NOT EXISTS idx_curve_vintage_base_source
ON curve_vintage (base_source_id);

CREATE INDEX IF NOT EXISTS idx_curve_vintage_sensitivity_source
ON curve_vintage (sensitivity_source_id);

CREATE TABLE IF NOT EXISTS curve_point (
    curve_point_id INTEGER PRIMARY KEY,
    vintage_id INTEGER NOT NULL REFERENCES curve_vintage(vintage_id) ON DELETE CASCADE,
    scenario_id TEXT,
    delta_mw REAL NOT NULL,
    absolute_requirement_mw REAL NOT NULL,
    scenario_rrp_per_mwh REAL NOT NULL,
    relative_price_per_mwh REAL NOT NULL,
    is_base INTEGER NOT NULL CHECK (is_base IN (0, 1)),
    point_origin TEXT NOT NULL CHECK (point_origin IN ('P5_DIRECT', 'P30_DIRECT')),
    quality_status TEXT NOT NULL CHECK (
        quality_status IN ('VALID', 'SUSPICIOUS', 'INCOMPLETE', 'FAILED')
    ),
    source_id INTEGER REFERENCES source_file(source_id) ON DELETE RESTRICT,
    source_member TEXT NOT NULL CHECK (length(source_member) > 0),
    source_row INTEGER NOT NULL CHECK (source_row > 0),
    source_column TEXT NOT NULL CHECK (length(source_column) > 0),
    source_point_key TEXT NOT NULL UNIQUE CHECK (length(source_point_key) > 0),
    UNIQUE (vintage_id, delta_mw),
    UNIQUE (vintage_id, scenario_id),
    CHECK (
        (is_base = 1 AND scenario_id IS NULL AND delta_mw = 0.0)
        OR (is_base = 0 AND scenario_id IS NOT NULL)
    )
) STRICT;

CREATE INDEX IF NOT EXISTS idx_curve_point_vintage
ON curve_point (vintage_id, delta_mw);

CREATE INDEX IF NOT EXISTS idx_curve_point_source
ON curve_point (source_id, source_member, source_row);

CREATE TABLE IF NOT EXISTS asof_state (
    asof_state_id INTEGER PRIMARY KEY,
    region_id TEXT NOT NULL CHECK (region_id IN ('NSW1', 'QLD1', 'VIC1', 'SA1', 'TAS1')),
    target_datetime TEXT NOT NULL CHECK (target_datetime LIKE '%+10:00'),
    as_of_datetime TEXT NOT NULL CHECK (as_of_datetime LIKE '%+10:00'),
    latest_p5_vintage_id INTEGER REFERENCES curve_vintage(vintage_id) ON DELETE RESTRICT,
    latest_p30_vintage_id INTEGER REFERENCES curve_vintage(vintage_id) ON DELETE RESTRICT,
    native_target_compatible INTEGER NOT NULL CHECK (native_target_compatible IN (0, 1)),
    availability_status TEXT NOT NULL CHECK (
        availability_status IN (
            'AVAILABLE',
            'P5_NOT_YET_AVAILABLE',
            'NO_NATIVE_P30_TARGET',
            'NO_ELIGIBLE_SOURCE',
            'SOURCE_QUALITY_FAILED',
            'TIMING_REJECTED'
        )
    ),
    UNIQUE (region_id, target_datetime, as_of_datetime),
    CHECK (as_of_datetime < target_datetime),
    CHECK (native_target_compatible = 1 OR latest_p30_vintage_id IS NULL)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_asof_state_target_asof
ON asof_state (region_id, target_datetime, as_of_datetime);

CREATE INDEX IF NOT EXISTS idx_asof_state_p5_vintage
ON asof_state (latest_p5_vintage_id);

CREATE INDEX IF NOT EXISTS idx_asof_state_p30_vintage
ON asof_state (latest_p30_vintage_id);

CREATE TABLE IF NOT EXISTS derived_curve (
    derived_curve_id INTEGER PRIMARY KEY,
    asof_state_id INTEGER NOT NULL REFERENCES asof_state(asof_state_id) ON DELETE CASCADE,
    method_version TEXT NOT NULL CHECK (length(method_version) > 0),
    source_p5_vintage_id INTEGER REFERENCES curve_vintage(vintage_id) ON DELETE RESTRICT,
    source_p30_vintage_id INTEGER REFERENCES curve_vintage(vintage_id) ON DELETE RESTRICT,
    fusion_status TEXT NOT NULL CHECK (
        fusion_status IN (
            'COMPOSITE_AVAILABLE_UNCALIBRATED',
            'P5_NOT_YET_AVAILABLE',
            'NO_NATIVE_P30_TARGET',
            'MISSING_P5_ANCHOR',
            'INCOMPLETE_P5_SCENARIO_SET',
            'INCOMPLETE_P30_SCENARIO_SET',
            'SOURCE_QUALITY_FAILED',
            'TIMING_MISMATCH',
            'CASE_ALIGNMENT_INVALID',
            'CALIBRATED_DISAGREEMENT_RULE_FAILED'
        )
    ),
    failure_reason TEXT,
    gap_minus_200 REAL,
    gap_plus_200 REAL,
    created_at TEXT NOT NULL CHECK (created_at LIKE '%+10:00'),
    UNIQUE (asof_state_id, method_version),
    CHECK (
        (fusion_status = 'COMPOSITE_AVAILABLE_UNCALIBRATED' AND failure_reason IS NULL)
        OR (fusion_status <> 'COMPOSITE_AVAILABLE_UNCALIBRATED' AND failure_reason IS NOT NULL)
    )
) STRICT;

CREATE INDEX IF NOT EXISTS idx_derived_curve_asof_method
ON derived_curve (asof_state_id, method_version);

CREATE INDEX IF NOT EXISTS idx_derived_curve_p5_vintage
ON derived_curve (source_p5_vintage_id);

CREATE INDEX IF NOT EXISTS idx_derived_curve_p30_vintage
ON derived_curve (source_p30_vintage_id);

CREATE TABLE IF NOT EXISTS derived_point (
    derived_point_id INTEGER PRIMARY KEY,
    derived_curve_id INTEGER NOT NULL REFERENCES derived_curve(derived_curve_id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    shock_mw REAL NOT NULL,
    absolute_requirement_mw REAL NOT NULL,
    absolute_price_per_mwh REAL NOT NULL,
    relative_price_per_mwh REAL NOT NULL,
    point_origin TEXT NOT NULL CHECK (
        point_origin IN ('P5_DIRECT', 'P30_DERIVED_ON_P5_BASE')
    ),
    source_p5_vintage_id INTEGER NOT NULL REFERENCES curve_vintage(vintage_id) ON DELETE RESTRICT,
    source_p30_vintage_id INTEGER NOT NULL REFERENCES curve_vintage(vintage_id) ON DELETE RESTRICT,
    UNIQUE (derived_curve_id, ordinal),
    UNIQUE (derived_curve_id, shock_mw)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_derived_point_curve
ON derived_point (derived_curve_id, ordinal);

CREATE INDEX IF NOT EXISTS idx_derived_point_p5_vintage
ON derived_point (source_p5_vintage_id);

CREATE INDEX IF NOT EXISTS idx_derived_point_p30_vintage
ON derived_point (source_p30_vintage_id);

CREATE TABLE IF NOT EXISTS derived_point_source (
    derived_point_id INTEGER NOT NULL REFERENCES derived_point(derived_point_id) ON DELETE CASCADE,
    native_curve_point_id INTEGER NOT NULL REFERENCES curve_point(curve_point_id) ON DELETE RESTRICT,
    lineage_role TEXT NOT NULL CHECK (length(lineage_role) > 0),
    PRIMARY KEY (derived_point_id, native_curve_point_id, lineage_role)
) WITHOUT ROWID, STRICT;

CREATE INDEX IF NOT EXISTS idx_derived_point_source_native
ON derived_point_source (native_curve_point_id, derived_point_id);

CREATE TABLE IF NOT EXISTS build_warning (
    build_warning_id INTEGER PRIMARY KEY,
    build_run_id INTEGER NOT NULL REFERENCES build_run(build_run_id) ON DELETE CASCADE,
    code TEXT NOT NULL CHECK (length(code) > 0),
    message TEXT NOT NULL CHECK (length(message) > 0),
    source TEXT,
    target_datetime TEXT CHECK (target_datetime IS NULL OR target_datetime LIKE '%+10:00')
) STRICT;

CREATE INDEX IF NOT EXISTS idx_build_warning_run
ON build_warning (build_run_id, code);

CREATE TABLE IF NOT EXISTS source_rejection (
    source_rejection_id INTEGER PRIMARY KEY,
    build_run_id INTEGER NOT NULL REFERENCES build_run(build_run_id) ON DELETE CASCADE,
    source_id INTEGER REFERENCES source_file(source_id) ON DELETE RESTRICT,
    source_table TEXT NOT NULL CHECK (length(source_table) > 0),
    source_member TEXT,
    source_row INTEGER CHECK (source_row IS NULL OR source_row > 0),
    target_datetime TEXT CHECK (target_datetime IS NULL OR target_datetime LIKE '%+10:00'),
    reason_code TEXT NOT NULL CHECK (length(reason_code) > 0),
    reason TEXT NOT NULL CHECK (length(reason) > 0)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_source_rejection_run_reason
ON source_rejection (build_run_id, reason_code, source_table);
