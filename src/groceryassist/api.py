"""The web API that a chat page or another program can use.

Run with: uv run uvicorn --factory groceryassist.api:create_app
Then open http://localhost:8000/docs to try it.
"""

import json
import logging
import math
import secrets
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Iterator, Sequence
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
from groceryassist.agent import Agent, OnProgress, open_agent
from groceryassist.config import Settings, get_settings
from groceryassist.guardrails import hide_personal_details
from groceryassist.limits import Limiter
from groceryassist.llm import Message, NoModelAvailableError
from groceryassist.logs import log_step, setup_logging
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


class SignIn:
    """Test sign-in with shared passwords from .env. Real customers would need real accounts."""

    def __init__(self, settings: Settings) -> None:
        self.database_url = str(settings.database_readonly_url)
        self.secret = required(settings.sign_in_secret, "SIGN_IN_SECRET")
        self.customer_password = required(settings.test_customer_password, "TEST_CUSTOMER_PASSWORD")
        self.staff_password = required(settings.staff_password, "STAFF_PASSWORD")

    def token(self, name: str, password: str) -> str | None:
        """A signed note saying who this is. Nobody can change it without our secret."""
        is_staff = name == STAFF
        expected = self.staff_password if is_staff else self.customer_password
        # Takes the same time for every wrong password, so timing gives no hints.
        if not secrets.compare_digest(password.encode(), expected.encode()):
            return None
        subject = STAFF if is_staff else self.find_customer(name)
        if subject is None:
            return None
        claims = {"sub": subject, "exp": datetime.now(UTC) + SIGN_IN_LASTS}
        return jwt.encode(claims, self.secret, algorithm="HS256")

    def find_customer(self, email: str) -> str | None:
        with psycopg.connect(self.database_url, connect_timeout=5) as connection:
            row = connection.execute(
                "SELECT customer_id FROM customers WHERE email = %s", (email,)
            ).fetchone()
        return str(row[0]) if row else None

    def user(self, token: str) -> User | None:
        try:
            claims = jwt.decode(
                token, self.secret, algorithms=["HS256"], options={"require": ["exp", "sub"]}
            )
        except jwt.InvalidTokenError:
            return None
        return User(None if claims["sub"] == STAFF else int(claims["sub"]))


def required(value: SecretStr | None, name: str) -> str:
    if value is None:
        raise RuntimeError(f"Set {name} in .env. See docs/setup.md, section 13.")
    return value.get_secret_value()


class Conversations:
    """Remembers recent chats, so "the eggs" makes sense after "which item?".

    Kept in memory: they are lost when the API restarts, and one process must serve them all.
    """

    LASTS_SECONDS = 3600
    MOST_MESSAGES = 10  # older ones are dropped, to keep requests to the AI small

    def __init__(self, most: int = 1000, clock: Callable[[], float] = time.monotonic) -> None:
        self.most = most
        self.clock = clock
        self.lock = threading.Lock()
        self.chats: OrderedDict[str, tuple[int, float, list[Message]]] = OrderedDict()

    def history(self, conversation_id: str, customer_id: int) -> list[Message] | None:
        """None if it is unknown, too old or someone else's, without saying which."""
        with self.lock:
            owner, last_used, messages = self.chats.get(conversation_id, (None, 0.0, []))
            if owner != customer_id or self.clock() - last_used > self.LASTS_SECONDS:
                return None
            return list(messages)

    def add(self, conversation_id: str, customer_id: int, new: Sequence[Message]) -> None:
        with self.lock:
            _, _, messages = self.chats.pop(conversation_id, (customer_id, 0.0, []))
            kept = [*messages, *new][-self.MOST_MESSAGES :]
            self.chats[conversation_id] = (customer_id, self.clock(), kept)
            while len(self.chats) > self.most:
                self.chats.popitem(last=False)  # the one that was used longest ago


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChatRequest(Body):
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    conversation_id: str | None = Field(default=None, description="Leave out to start a new chat")


class RefundMade(BaseModel):
    refund_id: int
    amount: Decimal
    status: Literal["paid", "waiting"]


class ChatReply(BaseModel):
    conversation_id: str
    reply: str
    sources: list[str] = Field(description="The policy sections behind the reply")
    refunds: list[RefundMade] = Field(description="What was really saved, whatever the reply says")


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
    role: Literal["customer", "staff"]


OpenAgent = Callable[[Settings, int], AbstractContextManager[Agent]]


def stop_if_too_many(limiter: Limiter, person: str) -> None:
    if seconds := limiter.wait(person):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Too many requests. Try again in {math.ceil(seconds / 60)} minutes.",
            headers={"Retry-After": str(seconds)},
        )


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
    conversations = Conversations()
    messages = Limiter(MESSAGES_PER_HOUR, 60 * 60)
    sign_ins = Limiter(SIGN_INS_PER_15_MINUTES, 15 * 60)
    app = FastAPI(
        title="GroceryAssist",
        version="1",
        description="AI customer support for a fictional online grocery store.",
    )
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
        """Use a customer's email, or "staff", with the test password from .env."""
        # By address and not by name, or anyone could lock staff out by guessing.
        stop_if_too_many(sign_ins, request.client.host if request.client else "unknown")
        token = sign_in.token(form.username, form.password)
        if token is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong name or password.")
        return Token(access_token=token, role="staff" if form.username == STAFF else "customer")

    @dataclass(frozen=True)
    class Turn:
        """One message that we have agreed to answer."""

        message: str
        customer_id: int
        conversation_id: str
        history: list[Message]

    def start_turn(body: ChatRequest, customer_id: Annotated[int, Depends(customer)]) -> Turn:
        stop_if_too_many(messages, str(customer_id))
        conversation_id = body.conversation_id or str(uuid.uuid4())
        history: list[Message] = []
        if body.conversation_id:
            found = conversations.history(conversation_id, customer_id)
            if found is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Start a new conversation.")
            history = found
        return Turn(body.message, customer_id, conversation_id, history)

    def finish_turn(turn: Turn, on_progress: OnProgress | None = None) -> ChatReply:
        with (
            monitoring.conversation(turn.conversation_id),
            open_agent(settings, turn.customer_id) as agent,
        ):
            answer = agent.reply(turn.message, history=turn.history, on_progress=on_progress)
        conversations.add(
            turn.conversation_id,
            turn.customer_id,
            [
                {"role": "user", "content": hide_personal_details(turn.message)},
                {"role": "assistant", "content": answer.text},
            ],
        )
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
