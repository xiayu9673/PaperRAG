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

# Freeze the first manual-coding archive layout for legacy imports.
CODING_TABLES = TABLES
RESEARCH_TABLES = (
    "qa_cases",
    "qa_case_links",
    "qa_notes",
    "qa_note_items",
    "qa_note_cases",
    "qa_revisions",
)
TABLES = CODING_TABLES + RESEARCH_TABLES

SCHEMA += """
CREATE TABLE IF NOT EXISTS qa_cases (
    space_id TEXT NOT NULL REFERENCES evidence_spaces(id) ON DELETE CASCADE,
    id TEXT NOT NULL, name TEXT NOT NULL, name_key TEXT NOT NULL, kind TEXT NOT NULL,
    period TEXT NOT NULL, attributes TEXT NOT NULL, rev INTEGER NOT NULL CHECK(rev>0),
    archived INTEGER NOT NULL CHECK(archived IN (0,1)),
    PRIMARY KEY(space_id,id), UNIQUE(space_id,name_key)
);
CREATE TABLE IF NOT EXISTS qa_case_links (
    space_id TEXT NOT NULL, case_id TEXT NOT NULL, item_id TEXT NOT NULL, relation TEXT NOT NULL,
    PRIMARY KEY(space_id,case_id,item_id),
    FOREIGN KEY(space_id,case_id) REFERENCES qa_cases(space_id,id) ON DELETE CASCADE,
    FOREIGN KEY(space_id,item_id) REFERENCES evidence_items(space_id,id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS qa_link_item ON qa_case_links(space_id,item_id);
CREATE TABLE IF NOT EXISTS qa_notes (
    space_id TEXT NOT NULL REFERENCES evidence_spaces(id) ON DELETE CASCADE,
    id TEXT NOT NULL, title TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL,
    cell TEXT NOT NULL, cell_key TEXT, rev INTEGER NOT NULL CHECK(rev>0),
    archived INTEGER NOT NULL CHECK(archived IN (0,1)),
    PRIMARY KEY(space_id,id)
);
CREATE UNIQUE INDEX IF NOT EXISTS qa_cell ON qa_notes(space_id,cell_key) WHERE archived=0;
CREATE TABLE IF NOT EXISTS qa_note_items (
    space_id TEXT NOT NULL, note_id TEXT NOT NULL, item_id TEXT NOT NULL,
    PRIMARY KEY(space_id,note_id,item_id),
    FOREIGN KEY(space_id,note_id) REFERENCES qa_notes(space_id,id) ON DELETE CASCADE,
    FOREIGN KEY(space_id,item_id) REFERENCES evidence_items(space_id,id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS qa_note_by_item ON qa_note_items(space_id,item_id);
CREATE TABLE IF NOT EXISTS qa_note_cases (
    space_id TEXT NOT NULL, note_id TEXT NOT NULL, case_id TEXT NOT NULL,
    PRIMARY KEY(space_id,note_id,case_id),
    FOREIGN KEY(space_id,note_id) REFERENCES qa_notes(space_id,id) ON DELETE CASCADE,
    FOREIGN KEY(space_id,case_id) REFERENCES qa_cases(space_id,id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS qa_note_by_case ON qa_note_cases(space_id,case_id);
CREATE TABLE IF NOT EXISTS qa_revisions (
    space_id TEXT NOT NULL REFERENCES evidence_spaces(id) ON DELETE CASCADE,
    target TEXT NOT NULL CHECK(target IN ('case','note')), id TEXT NOT NULL,
    rev INTEGER NOT NULL CHECK(rev>0), snapshot TEXT NOT NULL, stamp TEXT NOT NULL,
    PRIMARY KEY(space_id,target,id,rev)
);
"""
