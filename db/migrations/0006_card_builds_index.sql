-- GET /me/date-card looks up a user's card builds every 3 s while the app waits, and finished
-- jobs are never purged: without this it reads the whole table (server review, finding 2).
CREATE INDEX jobs_card_builds ON jobs ((payload->>'user_id'), id) WHERE kind = 'card.build';
