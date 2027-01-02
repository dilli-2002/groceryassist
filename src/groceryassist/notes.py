"""What customers asked us to remember, for their next chats too."""

from dataclasses import dataclass
from datetime import timedelta

from groceryassist.chats import connect_for_chats
from groceryassist.config import Settings

LONGEST = 150  # characters. The database checks this too.
MOST_NOTES = 10  # all of them go to the AI with every message
CUSTOMERS_KEEP = timedelta(days=365)


@dataclass(frozen=True)
class Note:
    note_id: int
    text: str


class Notes:
    """The notes of one person. Nobody else's can be read or deleted with this."""

    def __init__(
        self, settings: Settings, person: str, kept_for: timedelta = CUSTOMERS_KEEP
    ) -> None:
        self.settings = settings
        self.person = person
        self.kept_for = kept_for

    def all(self) -> list[Note]:
        with connect_for_chats(self.settings) as connection:
            rows = connection.execute(
                """
                SELECT note_id, note FROM notes
                WHERE person = %s AND expires_at > now() ORDER BY note_id
                """,
                (self.person,),
            ).fetchall()
        return [Note(*row) for row in rows]

    def add(self, text: str) -> bool:
        """False if there are too many. Hide personal details first."""
        with connect_for_chats(self.settings) as connection, connection.transaction():
            # One at a time for each person, so the limit also holds for quick clicks.
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (self.person,))
            connection.execute("DELETE FROM notes WHERE expires_at <= now()")
            saved = connection.execute(
                """
                INSERT INTO notes (person, note, expires_at)
                SELECT %(person)s, %(note)s, now() + %(kept_for)s
                WHERE (SELECT count(*) FROM notes
                       WHERE person = %(person)s AND note <> %(note)s) < %(most)s
                ON CONFLICT (person, note) DO UPDATE SET expires_at = excluded.expires_at
                """,
                {
                    "person": self.person,
                    "note": text,
                    "kept_for": self.kept_for,
                    "most": MOST_NOTES,
                },
            )
            return saved.rowcount == 1

    def delete(self, note_id: int) -> bool:
        with connect_for_chats(self.settings) as connection:
            return (
                connection.execute(
                    "DELETE FROM notes WHERE note_id = %s AND person = %s", (note_id, self.person)
                ).rowcount
                == 1
            )

    def delete_all(self) -> None:
        with connect_for_chats(self.settings) as connection:
            connection.execute("DELETE FROM notes WHERE person = %s", (self.person,))


def notes_of_customer(settings: Settings, customer_id: int) -> Notes:
    return Notes(settings, f"customer {customer_id}")
