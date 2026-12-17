-- A manually issued entry ticket can require sync or be limited to one test message.
ALTER TABLE members ADD COLUMN ticket_scope TEXT;
