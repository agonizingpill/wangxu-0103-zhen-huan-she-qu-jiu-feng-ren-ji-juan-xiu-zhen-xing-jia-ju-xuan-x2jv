CREATE TABLE machine_merges (
    merged TEXT PRIMARY KEY REFERENCES donated_machines(code),
    surviving TEXT NOT NULL REFERENCES donated_machines(code),
    kept_reservation TEXT REFERENCES kit_reservations(ref),
    keep_reason TEXT NOT NULL,
    suspected_reasons TEXT NOT NULL,
    verify_note TEXT NOT NULL,
    merged_by TEXT NOT NULL,
    CHECK(merged<>surviving)
);
CREATE INDEX merge_surviving ON machine_merges(surviving);
