-- A failed or aborted premiere no longer holds its chat's place, so it can be retried (A29).
DROP INDEX dates_one_premiere_per_chat;
CREATE UNIQUE INDEX dates_one_premiere_per_chat ON dates (chat_id)
    WHERE kind = 'premiere' AND status NOT IN ('failed', 'aborted');
