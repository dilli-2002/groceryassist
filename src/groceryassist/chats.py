"""Remember recent chats, so "the eggs" makes sense after "which item?"."""

import json
import uuid
from collections.abc import Sequence

import psycopg

from groceryassist.config import Settings
from groceryassist.llm import Message

LAST_MINUTES = 60
MOST_MESSAGES = 10  # older ones are dropped, to keep requests to the AI small


def connect_for_chats(settings: Settings) -> psycopg.Connection:
    return psycopg.connect(str(settings.database_chats_url), autocommit=True, connect_timeout=5)


class Chats:
    """Saved in the database, for an hour after the last message."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def history(self, chat_id: str, customer_id: int) -> list[Message] | None:
        """None if it is unknown, too old or someone else's, without saying which."""
        try:
            known = uuid.UUID(chat_id)
        except ValueError:
            return None
        with connect_for_chats(self.settings) as connection:
            row = connection.execute(
                """
                SELECT messages FROM chats
                WHERE chat_id = %s AND customer_id = %s
                  AND last_used > now() - make_interval(mins => %s)
                """,
                (known, customer_id, LAST_MINUTES),
            ).fetchone()
        return row[0] if row else None

    def add(self, chat_id: str, customer_id: int, new: Sequence[Message]) -> None:
        """Hide personal details first. This also deletes every chat that is too old."""
        with connect_for_chats(self.settings) as connection:
            connection.execute(
                "DELETE FROM chats WHERE last_used <= now() - make_interval(mins => %s)",
                (LAST_MINUTES,),
            )
            # One statement, so two messages at the same time cannot lose each other.
            connection.execute(
                f"""
                INSERT INTO chats (chat_id, customer_id, messages)
                VALUES (%(chat)s, %(customer)s, %(new)s)
                ON CONFLICT (chat_id) DO UPDATE SET
                    last_used = now(),
                    messages = jsonb_path_query_array(
                        chats.messages || excluded.messages, '$[last - {MOST_MESSAGES - 1} to last]'
                    )
                WHERE chats.customer_id = excluded.customer_id
                """,  # noqa: S608 - a fixed number
                {
                    "chat": uuid.UUID(chat_id),
                    "customer": customer_id,
                    "new": json.dumps(list(new)[-MOST_MESSAGES:]),
                },
            )
