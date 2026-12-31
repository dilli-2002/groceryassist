-- The API uses this user for chats, limits and sign-ins. It cannot see the store.
\getenv chats_password POSTGRES_CHATS_PASSWORD
CREATE ROLE groceryassist_chats LOGIN PASSWORD :'chats_password';
ALTER ROLE groceryassist_chats SET statement_timeout = '5s';
