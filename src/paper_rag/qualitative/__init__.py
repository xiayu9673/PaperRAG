"""Project-scoped manual coding. No external calls or changes to source documents."""

TABLES = ("qa_codes", "qa_versions", "qa_marks", "qa_changes")

SCHEMA = """
CREATE TABLE IF NOT EXISTS qa_codes (
    space_id TEXT NOT NULL REFERENCES evidence_spaces(id) ON DELETE CASCADE,
    id TEXT NOT NULL, parent_id TEXT, name TEXT NOT NULL, name_key TEXT NOT NULL,
    definition TEXT NOT NULL, inclusion TEXT NOT NULL, exclusion TEXT NOT NULL, example TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('draft','active','archived','merged')),
    merged_into TEXT, rev INTEGER NOT NULL CHECK(rev > 0),
    rule_rev INTEGER NOT NULL CHECK(rule_rev BETWEEN 1 AND rev),
    PRIMARY KEY (space_id,id),
    FOREIGN KEY (space_id,parent_id) REFERENCES qa_codes(space_id,id) DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (space_id,merged_into) REFERENCES qa_codes(space_id,id) DEFERRABLE INITIALLY DEFERRED
);
CREATE UNIQUE INDEX IF NOT EXISTS qa_siblings ON qa_codes(space_id,ifnull(parent_id,''),name_key);
CREATE INDEX IF NOT EXISTS qa_parent ON qa_codes(space_id,parent_id);

CREATE TABLE IF NOT EXISTS qa_versions (
    space_id TEXT NOT NULL, code_id TEXT NOT NULL, rev INTEGER NOT NULL,
    data TEXT NOT NULL, action TEXT NOT NULL, operation TEXT NOT NULL, stamp TEXT NOT NULL,
    PRIMARY KEY (space_id,code_id,rev),
    FOREIGN KEY (space_id,code_id) REFERENCES qa_codes(space_id,id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS qa_marks (
    space_id TEXT NOT NULL, item_id TEXT NOT NULL, code_id TEXT NOT NULL,
    rev INTEGER NOT NULL CHECK(rev>0), active INTEGER NOT NULL CHECK(active IN (0,1)),
    checked_rule INTEGER NOT NULL CHECK(checked_rule>=0), proof_key TEXT NOT NULL, memo TEXT NOT NULL,
    PRIMARY KEY (space_id,item_id,code_id),
    FOREIGN KEY (space_id,item_id) REFERENCES evidence_items(space_id,id) ON DELETE CASCADE,
    FOREIGN KEY (space_id,code_id) REFERENCES qa_codes(space_id,id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS qa_by_code ON qa_marks(space_id,code_id,active,item_id);
CREATE TABLE IF NOT EXISTS qa_changes (
    space_id TEXT NOT NULL, item_id TEXT NOT NULL, code_id TEXT NOT NULL,
    rev INTEGER NOT NULL, code_rev INTEGER NOT NULL,
    action TEXT NOT NULL, operation TEXT NOT NULL, stamp TEXT NOT NULL,
    active INTEGER NOT NULL CHECK(active IN (0,1)),
    checked_rule INTEGER NOT NULL CHECK(checked_rule>=0), proof_key TEXT NOT NULL, memo TEXT NOT NULL,
    PRIMARY KEY (space_id,item_id,code_id,rev),
    FOREIGN KEY (space_id,item_id,code_id) REFERENCES qa_marks(space_id,item_id,code_id) ON DELETE CASCADE,
    FOREIGN KEY (space_id,code_id,code_rev) REFERENCES qa_versions(space_id,code_id,rev) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS qa_operation ON qa_changes(space_id,operation);
"""
