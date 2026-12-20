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

# Process records are append-only. Live links follow excerpt deletion, while
# history retains only identifiers, researcher input and verification metadata.
FIELD_TABLES = TABLES
FINDING_TABLES = ("qa_process", "qa_process_items", "qa_snapshots", "qa_snapshot_items")
TABLES = FIELD_TABLES + FINDING_TABLES
SCHEMA += """
CREATE TABLE IF NOT EXISTS qa_process (
    space_id TEXT NOT NULL REFERENCES evidence_spaces(id) ON DELETE CASCADE,
    id TEXT NOT NULL, rev INTEGER NOT NULL CHECK(rev>0),
    kind TEXT NOT NULL CHECK(kind IN ('event','contest')),
    archived INTEGER NOT NULL CHECK(archived IN (0,1)),
    record TEXT NOT NULL, stamp TEXT NOT NULL,
    PRIMARY KEY(space_id,id,rev)
);
CREATE TABLE IF NOT EXISTS qa_process_items (
    space_id TEXT NOT NULL, record_id TEXT NOT NULL, rev INTEGER NOT NULL, item_id TEXT NOT NULL,
    PRIMARY KEY(space_id,record_id,item_id),
    FOREIGN KEY(space_id,record_id,rev) REFERENCES qa_process(space_id,id,rev) ON DELETE CASCADE,
    FOREIGN KEY(space_id,item_id) REFERENCES evidence_items(space_id,id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS qa_process_item ON qa_process_items(space_id,item_id);
CREATE TABLE IF NOT EXISTS qa_snapshots (
    space_id TEXT NOT NULL REFERENCES evidence_spaces(id) ON DELETE CASCADE,
    id TEXT NOT NULL, title TEXT NOT NULL, stamp TEXT NOT NULL,
    settings TEXT NOT NULL, report TEXT NOT NULL, checksum TEXT NOT NULL,
    PRIMARY KEY(space_id,id)
);
CREATE TABLE IF NOT EXISTS qa_snapshot_items (
    space_id TEXT NOT NULL, snapshot_id TEXT NOT NULL, item_id TEXT NOT NULL,
    PRIMARY KEY(space_id,snapshot_id,item_id),
    FOREIGN KEY(space_id,snapshot_id) REFERENCES qa_snapshots(space_id,id) ON DELETE CASCADE,
    FOREIGN KEY(space_id,item_id) REFERENCES evidence_items(space_id,id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS qa_snapshot_item ON qa_snapshot_items(space_id,item_id);
"""

# Deliberately no session IDs, bearer credentials or connection codes in these tables.
RESULT_TABLES = TABLES
TASK_TABLES = (
    "qa_tasks", "qa_grants", "qa_deliveries", "qa_receipts", "qa_decisions", "qa_task_links", "qa_audit"
)
TABLES = RESULT_TABLES + TASK_TABLES
SCHEMA += """
CREATE TABLE IF NOT EXISTS qa_tasks (
    space_id TEXT NOT NULL REFERENCES evidence_spaces(id) ON DELETE CASCADE,
    id TEXT NOT NULL, plan TEXT NOT NULL, digest TEXT NOT NULL, stamp TEXT NOT NULL,
    rev INTEGER NOT NULL DEFAULT 1 CHECK (rev>0), finished INTEGER NOT NULL DEFAULT 0 CHECK(finished IN (0,1)),
    PRIMARY KEY(space_id,id)
);
CREATE TABLE IF NOT EXISTS qa_grants (
    space_id TEXT NOT NULL, task TEXT NOT NULL, turn INTEGER NOT NULL,
    recipient TEXT NOT NULL, batches TEXT NOT NULL, stamp TEXT NOT NULL,
    PRIMARY KEY(space_id,task,turn),
    FOREIGN KEY(space_id,task) REFERENCES qa_tasks(space_id,id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS qa_deliveries (
    space_id TEXT NOT NULL, task TEXT NOT NULL, batch TEXT NOT NULL, turn INTEGER NOT NULL,
    attempt TEXT NOT NULL, stamp TEXT NOT NULL,
    PRIMARY KEY(space_id,task,batch,turn),
    UNIQUE(space_id,task,attempt),
    FOREIGN KEY(space_id,task,turn) REFERENCES qa_grants(space_id,task,turn) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS qa_receipts (
    space_id TEXT NOT NULL, task TEXT NOT NULL, batch TEXT NOT NULL, turn INTEGER NOT NULL,
    request TEXT NOT NULL, digest TEXT NOT NULL, result TEXT NOT NULL, stamp TEXT NOT NULL,
    PRIMARY KEY(space_id,task,batch), UNIQUE(space_id,task,request),
    FOREIGN KEY(space_id,task,batch,turn) REFERENCES qa_deliveries(space_id,task,batch,turn) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS qa_decisions (
    space_id TEXT NOT NULL, task TEXT NOT NULL, batch TEXT NOT NULL, candidate TEXT NOT NULL,
    rev INTEGER NOT NULL, decision TEXT NOT NULL, details TEXT NOT NULL, stamp TEXT NOT NULL,
    PRIMARY KEY(space_id,task,candidate,rev),
    FOREIGN KEY(space_id,task,batch) REFERENCES qa_receipts(space_id,task,batch) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS qa_task_links (
    space_id TEXT NOT NULL, task TEXT NOT NULL, item_id TEXT NOT NULL,
    PRIMARY KEY(space_id,task,item_id),
    FOREIGN KEY(space_id,task) REFERENCES qa_tasks(space_id,id) ON DELETE CASCADE,
    FOREIGN KEY(space_id,item_id) REFERENCES evidence_items(space_id,id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS qa_tasks_by_item ON qa_task_links(space_id,item_id);
CREATE TABLE IF NOT EXISTS qa_audit (
    space_id TEXT NOT NULL, task TEXT NOT NULL, turn INTEGER NOT NULL, event TEXT NOT NULL,
    details TEXT NOT NULL, stamp TEXT NOT NULL,
    FOREIGN KEY(space_id,task,turn) REFERENCES qa_grants(space_id,task,turn) ON DELETE CASCADE
);
"""

# A synthesis belongs to the particular authorized turn that supplied its
# evidence. No additional permissions are granted by enabling it.
RECEIPT_TABLES = TABLES
INSIGHT_TABLES = ("qa_insights", "qa_insight_decisions")
TABLES = RECEIPT_TABLES + INSIGHT_TABLES
SCHEMA += """
CREATE TABLE IF NOT EXISTS qa_insights (
    space_id TEXT NOT NULL, task TEXT NOT NULL, turn INTEGER NOT NULL,
    ordinal INTEGER NOT NULL CHECK(ordinal>0), candidate TEXT NOT NULL,
    digest TEXT NOT NULL, stamp TEXT NOT NULL,
    PRIMARY KEY(space_id,task,ordinal),
    FOREIGN KEY(space_id,task,turn) REFERENCES qa_grants(space_id,task,turn) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS qa_insight_decisions (
    space_id TEXT NOT NULL, task TEXT NOT NULL, ordinal INTEGER NOT NULL,
    rev INTEGER NOT NULL CHECK(rev>0), action TEXT NOT NULL, details TEXT NOT NULL,
    stamp TEXT NOT NULL,
    PRIMARY KEY(space_id,task,ordinal,rev),
    FOREIGN KEY(space_id,task,ordinal) REFERENCES qa_insights(space_id,task,ordinal) ON DELETE CASCADE
);
"""

# Local codebook decisions never enter an assistant's authorization scope.
SYNTHESIS_TABLES = TABLES
AUDIT_TABLES = ("qa_arrangements", "qa_aliases", "qa_reconciliations")
TABLES = SYNTHESIS_TABLES + AUDIT_TABLES
SCHEMA += """
CREATE TABLE IF NOT EXISTS qa_arrangements (
    space_id TEXT NOT NULL REFERENCES evidence_spaces(id) ON DELETE CASCADE,
    id TEXT NOT NULL, payload TEXT NOT NULL, digest TEXT NOT NULL,
    stamp TEXT NOT NULL, undone TEXT,
    PRIMARY KEY(space_id,id)
);
CREATE TABLE IF NOT EXISTS qa_aliases (
    space_id TEXT NOT NULL, alias TEXT NOT NULL, name TEXT NOT NULL,
    definition TEXT NOT NULL, code_id TEXT NOT NULL, code_rev INTEGER NOT NULL,
    operation TEXT NOT NULL, PRIMARY KEY(space_id,alias),
    FOREIGN KEY(space_id,code_id,code_rev) REFERENCES qa_versions(space_id,code_id,rev) ON DELETE CASCADE,
    FOREIGN KEY(space_id,operation) REFERENCES qa_arrangements(space_id,id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS qa_alias_dest ON qa_aliases(space_id,code_id);
CREATE TABLE IF NOT EXISTS qa_reconciliations (
    space_id TEXT NOT NULL, first_task TEXT NOT NULL, second_task TEXT NOT NULL,
    anchor TEXT NOT NULL, rev INTEGER NOT NULL CHECK(rev>0),
    basis TEXT NOT NULL, decision TEXT NOT NULL, reason TEXT NOT NULL, stamp TEXT NOT NULL,
    PRIMARY KEY(space_id,first_task,second_task,anchor,rev),
    FOREIGN KEY(space_id,first_task) REFERENCES qa_tasks(space_id,id) ON DELETE CASCADE,
    FOREIGN KEY(space_id,second_task) REFERENCES qa_tasks(space_id,id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS qa_recon_other ON qa_reconciliations(space_id,second_task);
"""

# Project arguments are versioned separately from the AI proposals they may cite.
CURATION_TABLES = TABLES
ARGUMENT_TABLES = ("qa_arguments","qa_argument_items")
TABLES = CURATION_TABLES + ARGUMENT_TABLES
SCHEMA += """
CREATE TABLE IF NOT EXISTS qa_arguments (
    space_id TEXT NOT NULL REFERENCES evidence_spaces(id) ON DELETE CASCADE,
    id TEXT NOT NULL, rev INTEGER NOT NULL CHECK(rev>0),
    archived INTEGER NOT NULL CHECK(archived IN (0,1)), stamp TEXT NOT NULL,
    record TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(space_id,id,rev)
);
CREATE TABLE IF NOT EXISTS qa_argument_items (
    space_id TEXT NOT NULL, argument TEXT NOT NULL, rev INTEGER NOT NULL, item_id TEXT NOT NULL,
    PRIMARY KEY(space_id,argument,item_id),
    FOREIGN KEY(space_id,argument,rev) REFERENCES qa_arguments(space_id,id,rev) ON DELETE CASCADE,
    FOREIGN KEY(space_id,item_id) REFERENCES evidence_items(space_id,id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS qa_argument_by_item ON qa_argument_items(space_id,item_id);
"""

# Exploration drafts and diagrams are private Studio records, never MCP grant scopes.
VERIFICATION_TABLES = TABLES
EXPLORATION_TABLES = ("qa_readings", "qa_queries", "qa_diagrams", "qa_diagram_items")
TABLES = VERIFICATION_TABLES + EXPLORATION_TABLES
SCHEMA += """
CREATE TABLE IF NOT EXISTS qa_readings (
    space_id TEXT NOT NULL, source_id TEXT NOT NULL, edition TEXT NOT NULL, source_rev TEXT NOT NULL,
    stamp TEXT NOT NULL, PRIMARY KEY(space_id,source_id,edition,source_rev),
    FOREIGN KEY(space_id,source_id) REFERENCES evidence_sources(space_id,id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS qa_queries (
    space_id TEXT NOT NULL REFERENCES evidence_spaces(id) ON DELETE CASCADE,
    id TEXT NOT NULL, name TEXT NOT NULL, plan TEXT NOT NULL, stamp TEXT NOT NULL,
    digest TEXT NOT NULL, PRIMARY KEY(space_id,id), UNIQUE(space_id,name)
);
CREATE TABLE IF NOT EXISTS qa_diagrams (
    space_id TEXT NOT NULL REFERENCES evidence_spaces(id) ON DELETE CASCADE,
    id TEXT NOT NULL, rev INTEGER NOT NULL CHECK(rev>0), archived INTEGER NOT NULL CHECK(archived IN (0,1)),
    record TEXT NOT NULL, stamp TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(space_id,id,rev)
);
CREATE TABLE IF NOT EXISTS qa_diagram_items (
    space_id TEXT NOT NULL, map_id TEXT NOT NULL, rev INTEGER NOT NULL, item_id TEXT NOT NULL,
    PRIMARY KEY(space_id,map_id,item_id),
    FOREIGN KEY(space_id,map_id,rev) REFERENCES qa_diagrams(space_id,id,rev) ON DELETE CASCADE,
    FOREIGN KEY(space_id,item_id) REFERENCES evidence_items(space_id,id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS qa_diagrams_by_item ON qa_diagram_items(space_id,item_id);
"""

# The exchange layer contains no active cross-project credentials.
VISUAL_TABLES = TABLES
EXCHANGE_TABLES = ("qa_refi_codes", "qa_refi_imports", "qa_panels", "qa_panel_votes", "qa_panel_decisions")
TABLES = VISUAL_TABLES + EXCHANGE_TABLES
SCHEMA += """
CREATE TABLE IF NOT EXISTS qa_refi_codes (
 space_id TEXT NOT NULL, code_id TEXT NOT NULL, guid TEXT NOT NULL, color TEXT NOT NULL,
 codable INTEGER NOT NULL CHECK(codable IN (0,1)),
 PRIMARY KEY(space_id,code_id), UNIQUE(space_id,guid),
 FOREIGN KEY(space_id,code_id) REFERENCES qa_codes(space_id,id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS qa_refi_imports (
 space_id TEXT NOT NULL REFERENCES evidence_spaces(id) ON DELETE CASCADE,
 digest TEXT NOT NULL, stamp TEXT NOT NULL, report TEXT NOT NULL, PRIMARY KEY(space_id,digest)
);
CREATE TABLE IF NOT EXISTS qa_panels (
 space_id TEXT NOT NULL REFERENCES evidence_spaces(id) ON DELETE CASCADE,
 id TEXT NOT NULL, rev INTEGER NOT NULL CHECK(rev>0), manifest TEXT NOT NULL, digest TEXT NOT NULL,
 stamp TEXT NOT NULL, revealed TEXT, closed TEXT, PRIMARY KEY(space_id,id)
);
CREATE TABLE IF NOT EXISTS qa_panel_votes (
 space_id TEXT NOT NULL, panel TEXT NOT NULL, slot TEXT NOT NULL, stamp TEXT NOT NULL,
 answers TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(space_id,panel,slot),
 FOREIGN KEY(space_id,panel) REFERENCES qa_panels(space_id,id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS qa_panel_decisions (
 space_id TEXT NOT NULL, panel TEXT NOT NULL, item TEXT NOT NULL, rev INTEGER NOT NULL CHECK(rev>0),
 stamp TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(space_id,panel,item,rev),
 FOREIGN KEY(space_id,panel) REFERENCES qa_panels(space_id,id) ON DELETE CASCADE
);
"""
