"""The web API that a chat page or another program can use.

Run with: uv run uvicorn --factory groceryassist.api:create_app
Then open http://localhost:8000/docs to try it.
"""

import json
import logging
import math
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from queue import SimpleQueue
from typing import Annotated, Any, Literal

import jwt
import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi import Path as PathValue
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints
from starlette.types import Scope

from groceryassist import monitoring
from groceryassist.accounts import Accounts, Role, tidy
from groceryassist.agent import Agent, OnProgress, open_agent
from groceryassist.chats import Chats
from groceryassist.config import Settings, get_settings
from groceryassist.guardrails import hide_personal_details
from groceryassist.limits import Limiter
from groceryassist.llm import Message, NoModelAvailableError
from groceryassist.logs import log_step, setup_logging
from groceryassist.notes import Notes, notes_of_customer
from groceryassist.policy_search import embedding_model
from groceryassist.refunds import connect_for_staff, decide_waiting, waiting_refunds

STAFF = "staff"
SIGN_IN_LASTS = timedelta(hours=1)

# The free AI models allow about 100 requests a day, and one message needs three or more.
MESSAGES_PER_HOUR = 30
SIGN_INS_PER_15_MINUTES = 10

PAGE = Path("web/dist")
BUSY = "The assistant is busy. Try again in a minute."
UNAVAILABLE = "The store is not available. Try again soon."

logger = logging.getLogger("groceryassist.api")


@dataclass(frozen=True)
class User:
    customer_id: int | None  # None for staff
    visit: str = ""  # a code for one visit to the demo, where strangers share customers


class SignIn:
    def __init__(self, settings: Settings) -> None:
        self.database_url = str(settings.database_readonly_url)
        self.secret = required(settings.sign_in_secret, "SIGN_IN_SECRET")
        self.accounts = Accounts(settings)

    def with_password(self, email: str, password: str) -> tuple[str, Role] | None:
        """A signed note saying who this is. Nobody can change it without our secret."""
        role = self.accounts.check(email, password)
        if role == "staff":
            return self.token(STAFF), role
        if role == "customer" and (customer_id := self.find_customer(email)):
            return self.token(str(customer_id)), role
        return None

    def as_demo(self) -> str | None:
        """A made-up customer with a recent order. Different ones, so visitors rarely share."""
        with psycopg.connect(self.database_url, connect_timeout=5) as connection:
            row = connection.execute("""
                SELECT customer_id FROM (
                    SELECT customer_id FROM orders
                    WHERE status = 'delivered'
                      AND order_id NOT IN (SELECT order_id FROM complaints)
                    ORDER BY delivered_at DESC LIMIT 50
                ) AS latest
                ORDER BY random() LIMIT 1
            """).fetchone()
        return self.token(str(row[0]), visit=uuid.uuid4().hex) if row else None

    def token(self, subject: str, visit: str = "") -> str:
        claims = {"sub": subject, "exp": datetime.now(UTC) + SIGN_IN_LASTS, "visit": visit}
        return jwt.encode(claims, self.secret, algorithm="HS256")

    def find_customer(self, email: str) -> int | None:
        with psycopg.connect(self.database_url, connect_timeout=5) as connection:
            row = connection.execute(
                "SELECT customer_id FROM customers WHERE email = %s", (tidy(email),)
            ).fetchone()
        return row[0] if row else None

    def user(self, token: str) -> User | None:
        try:
            claims = jwt.decode(
                token,
                self.secret,
                algorithms=["HS256"],
                options={"require": ["exp", "sub", "visit"]},
            )
        except jwt.InvalidTokenError:
            return None
        if claims["sub"] == STAFF:
            return User(None)
        return User(int(claims["sub"]), claims["visit"])


def required(value: SecretStr | None, name: str) -> str:
    if value is None:
        raise RuntimeError(f"Set {name} in .env. See docs/setup.md, step 13.")
    return value.get_secret_value()


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChatRequest(Body):
    message: Annotated[
        str,
        # Postgres cannot store the character 0.
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=2000, pattern=r"^[^\x00]*$"
        ),
    ]
    conversation_id: str | None = Field(default=None, description="Leave out to start a new chat")


class RefundMade(BaseModel):
    refund_id: int
    amount: Decimal
    status: Literal["paid", "waiting"]


class NoteOut(BaseModel):
    note_id: int
    text: str


class ChatReply(BaseModel):
    conversation_id: str
    reply: str
    sources: list[str] = Field(description="The policy sections behind the reply")
    refunds: list[RefundMade] = Field(description="What was really saved, whatever the reply says")
    remembered: list[str] = Field(description="New notes, which later chats will use")


class WaitingRefundOut(BaseModel):
    refund_id: int
    order_id: int
    amount: Decimal
    reason: str
    message: str
    requested_at: datetime


class RefundDecision(Body):
    decision: Literal["approve", "decline"]


class DecidedRefund(BaseModel):
    refund_id: int
    status: Literal["paid", "declined"]


class Token(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 - a fixed word, not a password
    role: Role


class Demo(BaseModel):
    available: bool


OpenAgent = Callable[[Settings, int, Notes], AbstractContextManager[Agent]]


def stop_if_too_many(limiter: Limiter, person: str) -> None:
    if seconds := limiter.wait(person):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Too many requests. Try again in {math.ceil(seconds / 60)} minutes.",
            headers={"Retry-After": str(seconds)},
        )


def find_address(request: Request, header: str | None) -> str:
    if header and (found := request.headers.get(header)):
        return found
    return request.client.host if request.client else "unknown"


def event(name: str, data: dict[str, Any]) -> str:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n"


class ChatPage(StaticFiles):
    """The built page. The browser may only run our own files and only talk to this API."""

    HEADERS = {
        "Content-Security-Policy": (
            "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
            "img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; "
            "frame-ancestors 'none'"
        ),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    }

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers.update(self.HEADERS)
        return response


def warm_up() -> None:
    """Load what the first customer would otherwise wait for."""
    with log_step(logger, "warm_up"):
        hide_personal_details("")
        try:
            embedding_model()
        except OSError:
            # Orders and refunds still work, so this is no reason not to start.
            logger.warning("policy search is not ready")


def create_app(settings: Settings | None = None, open_agent: OpenAgent = open_agent) -> FastAPI:
    """Tests pass their own settings and agent here."""
    if settings is None:
        settings = get_settings()
        setup_logging(settings.log_level, settings.secrets)
        logging.getLogger("LiteLLM").setLevel(logging.WARNING)  # our own log says the same
        monitoring.start(settings)  # it sends what is left by itself when the app stops
        warm_up()
    sign_in = SignIn(settings)
    chats = Chats(settings)
    messages = Limiter(settings, sign_in.secret, "messages", MESSAGES_PER_HOUR, 60 * 60)
    sign_ins = Limiter(settings, sign_in.secret, "sign-ins", SIGN_INS_PER_15_MINUTES, 15 * 60)
    app = FastAPI(
        title="GroceryAssist",
        version="1",
        description="AI customer support for a fictional online grocery store.",
    )

    def address(request: Request) -> str:
        return find_address(request, settings.address_header)

    bearer = OAuth2PasswordBearer(tokenUrl="/v1/sign-in")

    def signed_in(token: Annotated[str, Depends(bearer)]) -> User:
        user = sign_in.user(token)
        if user is None:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "Sign in again.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return user

    def customer(user: Annotated[User, Depends(signed_in)]) -> int:
        if user.customer_id is None:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Only customers can chat.")
        return user.customer_id

    def counted_as(user: Annotated[User, Depends(signed_in)], request: Request) -> str:
        """Whose messages these are. A new demo must not give a visitor new messages."""
        return f"demo {address(request)}" if user.visit else str(user.customer_id)

    def notes(
        user: Annotated[User, Depends(signed_in)], customer_id: Annotated[int, Depends(customer)]
    ) -> Notes:
        if user.visit:
            return Notes(settings, f"demo {user.visit}", SIGN_IN_LASTS)
        return notes_of_customer(settings, customer_id)

    def staff(user: Annotated[User, Depends(signed_in)]) -> None:
        if user.customer_id is not None:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Only staff can do this.")

    def staff_database() -> Iterator[psycopg.Connection]:
        with connect_for_staff(settings) as connection:
            yield connection

    @app.exception_handler(psycopg.OperationalError)
    def database_is_down(_: Request, __: Exception) -> JSONResponse:
        return JSONResponse({"detail": UNAVAILABLE}, 503)

    @app.exception_handler(NoModelAvailableError)
    def no_model(_: Request, __: Exception) -> JSONResponse:
        return JSONResponse({"detail": BUSY}, 503)

    # These are ordinary functions, not async ones, because they wait for the database and
    # the AI. FastAPI runs them in threads, so one slow chat does not hold up the others.

    @app.get("/v1/alive")
    def alive() -> dict[str, str]:
        """Is the API running? This leaves the database alone, so that it can sleep."""
        return {"status": "ok"}

    @app.get("/v1/health")
    def health() -> dict[str, str]:
        """Is the API running, and can it reach the database?"""
        with psycopg.connect(str(settings.database_readonly_url), connect_timeout=5) as connection:
            connection.execute("SELECT 1")
        return {"status": "ok"}

    @app.post("/v1/sign-in")
    def sign_in_with_password(
        form: Annotated[OAuth2PasswordRequestForm, Depends()], request: Request
    ) -> Token:
        """Accounts are made with: uv run python -m groceryassist.accounts"""
        # By address and not by name, or anyone could lock staff out by guessing.
        stop_if_too_many(sign_ins, address(request))
        found = sign_in.with_password(form.username, form.password)
        if found is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong email or password.")
        token, role = found
        return Token(access_token=token, role=role)

    @app.get("/v1/demo")
    def demo() -> Demo:
        """Can visitors try the store without an account?"""
        return Demo(available=settings.demo_sign_in)

    @app.post("/v1/demo")
    def start_demo(request: Request) -> Token:
        """Sign in as a made-up customer, without a password."""
        if not settings.demo_sign_in:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no demo here.")
        stop_if_too_many(sign_ins, address(request))
        token = sign_in.as_demo()
        if token is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, UNAVAILABLE)
        return Token(access_token=token, role="customer")

    @dataclass(frozen=True)
    class Turn:
        """One message that we have agreed to answer."""

        message: str
        customer_id: int
        conversation_id: str
        history: list[Message]
        notes: Notes

    def start_turn(
        body: ChatRequest,
        customer_id: Annotated[int, Depends(customer)],
        person: Annotated[str, Depends(counted_as)],
        notes: Annotated[Notes, Depends(notes)],
    ) -> Turn:
        stop_if_too_many(messages, person)
        conversation_id = body.conversation_id or str(uuid.uuid4())
        history: list[Message] = []
        if body.conversation_id:
            found = chats.history(conversation_id, customer_id)
            if found is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Start a new conversation.")
            history = found
        return Turn(body.message, customer_id, conversation_id, history, notes)

    def finish_turn(turn: Turn, on_progress: OnProgress | None = None) -> ChatReply:
        with (
            monitoring.conversation(turn.conversation_id),
            open_agent(settings, turn.customer_id, turn.notes) as agent,
        ):
            answer = agent.reply(turn.message, history=turn.history, on_progress=on_progress)
        try:
            chats.add(
                turn.conversation_id,
                turn.customer_id,
                [
                    {"role": "user", "content": hide_personal_details(turn.message)},
                    {"role": "assistant", "content": hide_personal_details(answer.text)},
                ],
            )
        except psycopg.Error:
            # A refund may have been made, so the customer must still get the reply.
            logger.exception("chat not saved")
        return ChatReply(
            conversation_id=turn.conversation_id,
            reply=answer.text,
            sources=list(answer.sources),
            refunds=[
                RefundMade.model_validate(
                    {"refund_id": one.refund_id, "amount": one.amount, "status": one.outcome}
                )
                for one in answer.refunds
            ],
            remembered=list(answer.remembered),
        )

    @app.post("/v1/chat")
    def chat(turn: Annotated[Turn, Depends(start_turn)]) -> ChatReply:
        """Send a message. Pass the conversation_id back to continue the same chat."""
        return finish_turn(turn)

    @app.post("/v1/chat/stream", response_class=StreamingResponse)
    def chat_stream(turn: Annotated[Turn, Depends(start_turn)]) -> StreamingResponse:
        """The same, but shows the reply while it is written.

        Server-sent events: `tool` when the agent looks something up, `text` for the next
        piece, `restart` to forget the pieces so far, then one `done` or `error`. Always
        replace the pieces with the reply in `done`: it is the checked one.
        """
        events: SimpleQueue[str | None] = SimpleQueue()

        def work() -> None:
            try:
                reply = finish_turn(
                    turn, lambda one: events.put(event(one.kind, {"value": one.value}))
                )
                events.put(event("done", reply.model_dump(mode="json")))
            except NoModelAvailableError:
                events.put(event("error", {"detail": BUSY}))
            except psycopg.OperationalError:
                events.put(event("error", {"detail": UNAVAILABLE}))
            except Exception:
                logger.exception("chat failed")
                events.put(event("error", {"detail": "Something went wrong. Try again."}))
            finally:
                events.put(None)

        # In its own thread, so a refund is finished and remembered even if the customer
        # closes the page halfway.
        threading.Thread(target=work).start()
        return StreamingResponse(
            iter(events.get, None),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.get("/v1/notes")
    def list_notes(notes: Annotated[Notes, Depends(notes)]) -> list[NoteOut]:
        """What the customer asked us to remember."""
        return [NoteOut.model_validate(one, from_attributes=True) for one in notes.all()]

    @app.delete("/v1/notes", status_code=status.HTTP_204_NO_CONTENT)
    def delete_notes(notes: Annotated[Notes, Depends(notes)]) -> None:
        """Forget everything about this customer's wishes."""
        notes.delete_all()

    @app.delete("/v1/notes/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
    def delete_note(
        note_id: Annotated[int, PathValue(ge=1, le=2_147_483_647)],
        notes: Annotated[Notes, Depends(notes)],
    ) -> None:
        if not notes.delete(note_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such note.")

    @app.get("/v1/refunds/waiting", dependencies=[Depends(staff)])
    def list_waiting(
        connection: Annotated[psycopg.Connection, Depends(staff_database)],
    ) -> list[WaitingRefundOut]:
        """Staff only: the refunds that need a decision, oldest first."""
        return [
            WaitingRefundOut.model_validate(one, from_attributes=True)
            for one in waiting_refunds(connection)
        ]

    @app.post("/v1/refunds/{refund_id}/decision", dependencies=[Depends(staff)])
    def decide_refund(
        refund_id: Annotated[int, PathValue(ge=1, le=2_147_483_647)],
        body: RefundDecision,
        connection: Annotated[psycopg.Connection, Depends(staff_database)],
    ) -> DecidedRefund:
        """Staff only: approve or decline a waiting refund."""
        if not decide_waiting(connection, refund_id, body.decision == "approve"):
            raise HTTPException(
                status.HTTP_409_CONFLICT, f"Refund {refund_id} is not waiting for a decision."
            )
        return DecidedRefund(
            refund_id=refund_id, status="paid" if body.decision == "approve" else "declined"
        )

    if PAGE.is_dir():  # after "npm run build", see docs/setup.md
        app.mount("/", ChatPage(directory=PAGE, html=True))
    return app
