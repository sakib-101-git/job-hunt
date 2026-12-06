-- The owner's applications (`jobhunt apply`): one row per job the owner applies
-- to, drafted from their CV facts in the approved style, then sent by email or
-- prepared for a portal. Statuses:
--   queued        an email waiting for its paced send
--   sent          emailed (sent_at)
--   failed        gave up after sending.max_attempts
--   portal_ready  to be submitted by the owner on apply_url
--   submitted     the owner submitted it on the portal
--   skipped       the owner decided not to apply
-- synced_at: when the row last reached the tracker (Google Sheet or workbook);
-- a row whose updated_at is later is synced again.
CREATE TABLE applications (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    job_id      INTEGER NOT NULL REFERENCES jobs (id) ON DELETE CASCADE,
    fingerprint TEXT    NOT NULL,
    score       REAL    NOT NULL CHECK (score BETWEEN 0 AND 10),
    channel     TEXT    NOT NULL CHECK (channel IN ('email', 'portal')),
    to_address  TEXT    CHECK ((channel = 'email') = (to_address IS NOT NULL)),
    evidence    TEXT,
    apply_url   TEXT    NOT NULL,
    subject     TEXT    NOT NULL,
    body        TEXT    NOT NULL,
    facts_json  TEXT    NOT NULL CHECK (json_valid(facts_json)),
    style_hash  TEXT    NOT NULL,
    status      TEXT    NOT NULL
                CHECK (status IN ('queued', 'sent', 'failed', 'portal_ready', 'submitted', 'skipped')),
    attempts    INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    last_error  TEXT,
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL,
    sent_at     TEXT,
    synced_at   TEXT,
    UNIQUE (user_id, fingerprint)
) STRICT;

CREATE INDEX applications_queued ON applications (created_at) WHERE status = 'queued';
CREATE INDEX applications_sent ON applications (user_id, sent_at) WHERE sent_at IS NOT NULL;
