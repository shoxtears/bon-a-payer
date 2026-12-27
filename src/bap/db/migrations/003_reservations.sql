ALTER TABLE postings DROP CONSTRAINT postings_state_check;
ALTER TABLE postings ADD CONSTRAINT postings_state_check CHECK (
    state IN ('ready', 'dispatched', 'confirmed', 'rejected', 'unresolved', 'void', 'discrepant')
);

-- One row per supplier. A reservation locks it, and raises it when it adds or moves goods, so
-- that a reservation made on an older reading of the other rows is refused.
CREATE TABLE supplier_revisions (
    supplier_id text PRIMARY KEY,
    revision bigint NOT NULL DEFAULT 0
);
