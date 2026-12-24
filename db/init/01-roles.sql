-- The agent's lookups use this user, so they can read data but never change it.
\getenv readonly_password POSTGRES_READONLY_PASSWORD
CREATE ROLE groceryassist_readonly LOGIN PASSWORD :'readonly_password';

-- Stop a badly written query from running forever.
ALTER ROLE groceryassist_readonly SET statement_timeout = '5s';
