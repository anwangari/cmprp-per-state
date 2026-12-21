-- DuckDB DDL. Mirrors docs/DATA_DICTIONARY.md; tests/test_schema_contract.py enforces it.
-- No CHECK on close_date >= open_date: the quality gate reports it (B17).

CREATE TABLE IF NOT EXISTS opportunities (
    opportunity_id VARCHAR PRIMARY KEY,
    state_abb VARCHAR CHECK (regexp_full_match(state_abb, '[A-Z]{2}')),
    state_name VARCHAR,
    title VARCHAR,
    administering_agency VARCHAR,
    eligible_applicants VARCHAR[] CHECK (list_has_all(['nursing_facility', 'resident_or_family_council', 'ombudsman_program', 'nonprofit', 'academic_institution', 'qio', 'government_agency', 'other'], eligible_applicants) AND len(eligible_applicants) = list_aggregate(eligible_applicants, 'count')),
    intake_type VARCHAR CHECK (intake_type IN ('rolling', 'annual_cycle', 'recurring_windows', 'one_time')),
    open_date DATE,
    close_date DATE,
    open_date_basis VARCHAR CHECK (open_date_basis IN ('stated', 'derived', 'unknown')),
    close_date_basis VARCHAR CHECK (close_date_basis IN ('stated', 'derived', 'unknown')),
    status VARCHAR CHECK (status IN ('open', 'upcoming', 'closed', 'unknown')),
    funding_min DECIMAL(14,2),
    funding_max DECIMAL(14,2),
    funding_basis VARCHAR CHECK (funding_basis IN ('project', 'facility', 'group')),
    funding_source VARCHAR CHECK (funding_source IN ('state_stated', 'federal_default')),
    application_method VARCHAR CHECK (application_method IN ('email', 'online', 'mail')),
    application_contact VARCHAR,
    source_url VARCHAR,
    first_seen DATE,
    last_checked DATE,
    last_changed DATE,
    extracted_by VARCHAR,
    review_status VARCHAR CHECK (review_status IN ('auto_passed', 'flagged', 'human_verified'))
);

CREATE TABLE IF NOT EXISTS requirements (
    requirement_id VARCHAR PRIMARY KEY,
    opportunity_id VARCHAR,
    state_abb VARCHAR CHECK (regexp_full_match(state_abb, '[A-Z]{2}')),
    scope VARCHAR CHECK (scope IN ('federal', 'state')),
    kind VARCHAR CHECK (kind IN ('eligibility', 'allowable_use', 'unallowable_use', 'required_document', 'submission_rule', 'budget_rule', 'reporting', 'other')),
    requirement VARCHAR,
    evidence_quote VARCHAR,
    quote_verified BOOLEAN,
    source_url VARCHAR
);

CREATE TABLE IF NOT EXISTS states (
    state_abb VARCHAR PRIMARY KEY CHECK (regexp_full_match(state_abb, '[A-Z]{2}')),
    state_name VARCHAR,
    has_public_page BOOLEAN,
    program_page_url VARCHAR,
    agency VARCHAR,
    contact_email VARCHAR,
    contact_phone VARCHAR,
    mailing_address VARCHAR,
    contact_page_url VARCHAR,
    contact_source_url VARCHAR,
    contact_verified DATE,
    opportunity_count INTEGER,
    open_count INTEGER,
    last_checked DATE,
    fetch_status VARCHAR CHECK (fetch_status IN ('ok', 'failed', 'no_public_page'))
);

CREATE TABLE IF NOT EXISTS federal_caps (
    category VARCHAR PRIMARY KEY,
    cap_per_facility_per_year DECIMAL(14,2),
    multi_year_max DECIMAL(14,2),
    max_duration_months INTEGER,
    source_url VARCHAR
);

CREATE TABLE IF NOT EXISTS evidence (
    opportunity_id VARCHAR,
    field VARCHAR,
    quote VARCHAR,
    quote_verified BOOLEAN,
    source_url VARCHAR
);
