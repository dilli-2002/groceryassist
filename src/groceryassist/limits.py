"""Limits how often one person can do something."""

import hashlib
import hmac
import math

import psycopg

from groceryassist.chats import connect_for_chats
from groceryassist.config import Settings

LONGEST_SECONDS = 60 * 60  # uses older than this are deleted, so no limit may be longer


class Limiter:
    """Allows a number of uses in any period of this many seconds.

    Counted in the database, so a restart does not reset it and every copy of the API
    shares it. The name keeps limits for different things apart.
    """

    def __init__(self, settings: Settings, secret: str, name: str, most: int, seconds: int) -> None:
        if seconds > LONGEST_SECONDS:
            raise ValueError("uses are not kept for that long")
        self.settings = settings
        self.secret = secret
        self.name = name
        self.most = most
        self.seconds = seconds

    def code(self, person: str) -> str:
        """Stands for the person, who may be an internet address. Useless without the secret."""
        text = f"{self.name}:{person}".encode()
        return hmac.new(self.secret.encode(), text, hashlib.sha256).hexdigest()

    def wait(self, person: str) -> int:
        """Count one use and return 0, or return the seconds to wait first."""
        code = self.code(person)
        with connect_for_chats(self.settings) as connection, connection.transaction():
            # One at a time for each person, or many at once could all see room for one more.
            connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (code,))
            left = self.seconds_left(connection, code)
            if left > 0:
                return math.ceil(left)
            connection.execute(
                "DELETE FROM recent_uses WHERE used_at < now() - make_interval(secs => %s)",
                (LONGEST_SECONDS,),
            )
            # Not now(), which is when the wait for our turn began.
            connection.execute(
                "INSERT INTO recent_uses (person, used_at) VALUES (%s, clock_timestamp())", (code,)
            )
        return 0

    def seconds_left(self, connection: psycopg.Connection, code: str) -> float:
        """Until the oldest use that fills the limit no longer counts."""
        row = connection.execute(
            """
            SELECT extract(epoch FROM used_at - clock_timestamp()) + %(seconds)s
            FROM recent_uses
            WHERE person = %(code)s
              AND used_at > clock_timestamp() - make_interval(secs => %(seconds)s)
            ORDER BY used_at DESC
            OFFSET %(others)s LIMIT 1
            """,
            {"seconds": self.seconds, "code": code, "others": self.most - 1},
        ).fetchone()
        return float(row[0]) if row else 0
