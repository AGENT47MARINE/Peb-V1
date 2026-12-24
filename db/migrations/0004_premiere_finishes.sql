-- Who has watched a premiere to the end: the recap shows its reactions only to them, so the
-- other side's reactions cannot spoil it (final review D-I1, contract 2).
CREATE TABLE premiere_finishes (
    date_id     bigint NOT NULL REFERENCES dates(id) ON DELETE CASCADE,
    user_id     bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    finished_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (date_id, user_id)
);
