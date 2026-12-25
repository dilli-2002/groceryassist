-- Only the refund tool uses this user. A migration decides which rows it may add.
\getenv refunds_password POSTGRES_REFUNDS_PASSWORD
CREATE ROLE groceryassist_refunds LOGIN PASSWORD :'refunds_password';
ALTER ROLE groceryassist_refunds SET statement_timeout = '5s';
