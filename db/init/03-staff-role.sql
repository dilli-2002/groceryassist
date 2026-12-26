-- Only staff decisions use this user. A migration decides what it may change.
\getenv staff_password POSTGRES_STAFF_PASSWORD
CREATE ROLE groceryassist_staff LOGIN PASSWORD :'staff_password';
ALTER ROLE groceryassist_staff SET statement_timeout = '5s';
