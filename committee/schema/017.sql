-- A version belongs to the people who received it. A reused seat alone is
-- insufficient evidence of membership once a line enables member groups.
ALTER TABLE versions ADD COLUMN assignee_generation INTEGER;
ALTER TABLE versions ADD COLUMN reviewer_generation INTEGER;
ALTER TABLE versions ADD COLUMN head_revisions TEXT;
