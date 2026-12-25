-- Where the reader put a series on the shelf (ADR-0028). NULL: never placed, shown after the
-- placed ones.
ALTER TABLE series ADD COLUMN position INTEGER;
