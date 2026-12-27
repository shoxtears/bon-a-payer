-- What the list and the detail of the interface show of an invoice. The API creates the row,
-- the worker writes what it read. Phase and history come from ``events`` and ``postings``.
CREATE TABLE invoices (
    seq bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    document text PRIMARY KEY,
    file_name text NOT NULL DEFAULT '',
    received_on date NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    supplier text,
    number text,
    total numeric,
    currency text,
    reading jsonb,
    link jsonb,
    posted_values jsonb
);

-- The stop of the dial in force, next to the mode and the kill switch.
ALTER TABLE settings ADD COLUMN dial_alpha numeric NOT NULL DEFAULT 0.01;

CREATE INDEX events_by_workflow ON events (workflow_id, id);
