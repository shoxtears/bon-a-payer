CREATE TABLE settings (
    only_row boolean PRIMARY KEY DEFAULT true CHECK (only_row),
    mode text NOT NULL DEFAULT 'shadow' CHECK (mode IN ('shadow', 'assisted', 'automatic')),
    kill_switch boolean NOT NULL DEFAULT false
);
INSERT INTO settings DEFAULT VALUES;

CREATE TABLE postings (
    business_key text NOT NULL UNIQUE,
    state text NOT NULL
        CHECK (state IN ('ready', 'dispatched', 'confirmed', 'rejected', 'unresolved')),
    reference text NOT NULL UNIQUE,
    payload_hash text NOT NULL,
    request jsonb NOT NULL,
    workflow_id text NOT NULL,
    run_id text NOT NULL,
    -- Counts the times the row became READY. A dispatch or a result that names an older
    -- attempt changes nothing, however late it runs.
    attempt integer NOT NULL DEFAULT 1,
    erp_entry_id text,
    detail text NOT NULL DEFAULT '',
    dispatched_at timestamptz,
    -- The ledger of this accounting day, once closed, holds the request if the ERP ever got it.
    settle_day date,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- The audit trail. Rows with a step are written at most once per workflow and step.
CREATE TABLE events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    workflow_id text NOT NULL,
    step text,
    actor text NOT NULL,
    action text NOT NULL,
    data jsonb NOT NULL,
    at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (workflow_id, step)
);

CREATE FUNCTION refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
END $$;

CREATE TRIGGER events_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON events
    FOR EACH STATEMENT EXECUTE FUNCTION refuse_change();
