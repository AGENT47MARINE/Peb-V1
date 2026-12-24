-- A premiere's recap can be reported: target_id is the premiere's date id (contract 4).
ALTER TABLE abuse_reports DROP CONSTRAINT abuse_reports_target_kind_check;
ALTER TABLE abuse_reports ADD CONSTRAINT abuse_reports_target_kind_check
    CHECK (target_kind IN ('user', 'message', 'turn', 'trailer', 'persona_reply', 'recap'));
