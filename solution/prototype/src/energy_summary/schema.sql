CREATE TABLE IF NOT EXISTS homes (
    home_id text NOT NULL,
    country text NOT NULL CHECK (country IN ('SE', 'NO')),
    price_area text NOT NULL,
    timezone text NOT NULL,
    valid_from date NOT NULL,
    valid_to date,
    PRIMARY KEY (home_id, valid_from)
);

CREATE TABLE IF NOT EXISTS subscriptions (
    subscription_id text PRIMARY KEY,
    home_id text NOT NULL,
    tariff_type text NOT NULL CHECK (tariff_type IN ('dynamic', 'fixed')),
    monthly_fee numeric NOT NULL,
    fixed_price_original numeric,
    fixed_price_per_kwh numeric,
    currency text NOT NULL,
    started_at date NOT NULL,
    ended_at date,
    CHECK ((tariff_type = 'fixed') = (fixed_price_per_kwh IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS spot_prices (
    price_area text NOT NULL,
    hour_utc timestamptz NOT NULL,
    price_original numeric NOT NULL,
    unit_original text NOT NULL,
    unit_inferred boolean NOT NULL,
    price_per_kwh numeric NOT NULL,
    currency text NOT NULL,
    PRIMARY KEY (price_area, hour_utc)
);

CREATE TABLE IF NOT EXISTS hourly_readings (
    home_id text NOT NULL,
    hour_utc timestamptz NOT NULL,
    measured_at_local timestamp NOT NULL,
    kwh numeric NOT NULL,
    kwh_original numeric NOT NULL,
    source text NOT NULL,
    ingested_at_utc timestamptz NOT NULL,
    quality_flags text[] NOT NULL,
    PRIMARY KEY (home_id, hour_utc)
);

CREATE TABLE IF NOT EXISTS monthly_summaries (
    home_id text NOT NULL,
    month date NOT NULL,
    timezone text NOT NULL,
    currency text NOT NULL,
    tariff_type text NOT NULL,
    consumption_kwh numeric,
    energy_cost numeric(14, 2),
    monthly_fee numeric(10, 2),
    total_cost numeric(14, 2),
    average_spot_price numeric(12, 6),
    expected_hours smallint NOT NULL,
    hours_with_consumption smallint NOT NULL,
    hours_with_price smallint NOT NULL,
    unsubscribed_hours smallint NOT NULL,
    completeness_status text NOT NULL,
    status text NOT NULL,
    calculated_at timestamptz NOT NULL,
    job_run_id bigint NOT NULL,
    PRIMARY KEY (home_id, month)
);

CREATE TABLE IF NOT EXISTS rejected_rows (
    id bigserial PRIMARY KEY,
    job_run_id bigint NOT NULL,
    source_file text NOT NULL,
    line_number integer NOT NULL,
    reason text NOT NULL,
    raw_row jsonb NOT NULL
);

CREATE TABLE IF NOT EXISTS job_runs (
    job_run_id bigserial PRIMARY KEY,
    started_at timestamptz NOT NULL,
    finished_at timestamptz,
    status text NOT NULL CHECK (status IN ('running', 'succeeded', 'failed')),
    rows_read integer NOT NULL,
    rows_rejected integer NOT NULL
);
