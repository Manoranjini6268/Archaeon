-- Repositories imported from a URL live in a managed bare clone; source_url is the
-- canonical remote they are downloaded from (NULL for local folders).
ALTER TABLE repositories ADD COLUMN source_url TEXT;
CREATE INDEX repositories_source_url ON repositories(source_url);
