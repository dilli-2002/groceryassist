-- The API uses this user to remember chats and count requests, and for nothing else.
\getenv chats_password POSTGRES_CHATS_PASSWORD
CREATE ROLE groceryassist_chats LOGIN PASSWORD :'chats_password';
ALTER ROLE groceryassist_chats SET statement_timeout = '5s';
