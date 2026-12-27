SET LOCAL lock_timeout = '5s';

-- Earlier applications have only the account and login.
ALTER TABLE event_moderation
    ADD COLUMN sender_name TEXT CHECK (char_length(btrim(sender_name)) BETWEEN 1 AND 241),
    ADD COLUMN contact_kind TEXT CHECK (contact_kind IN ('telegram', 'email')),
    ADD COLUMN contact TEXT CHECK (char_length(btrim(contact)) BETWEEN 1 AND 254),
    ADD CONSTRAINT moderation_sender_complete CHECK (num_nonnulls(sender_name, contact_kind, contact) IN (0, 3));
