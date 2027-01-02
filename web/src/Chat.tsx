import { type FormEvent, type KeyboardEvent, useEffect, useRef, useState } from "react";

import { ApiError, type Refund, sendMessage } from "./api";
import { Notes } from "./Notes";

const STEPS: Record<string, string> = {
  my_orders: "Looking up your orders",
  order_details: "Opening your order",
  check_refund: "Checking the refund rules",
  request_refund: "Requesting your refund",
  policy_answer: "Reading the store policies",
  find_products: "Searching our products",
  remember: "Saving a note",
  forget: "Deleting a note",
};

const IDEAS = [
  "Where is my latest order?",
  "What can I do if my eggs arrive cracked?",
  "Do you sell oat milk?",
  "Remember that I'm vegetarian.",
];

type Line = {
  id: number;
  from: "customer" | "store";
  text: string;
  sources?: string[];
  refunds?: Refund[];
  remembered?: string[];
};

type Props = { token: string; onSignedOut: (why: string) => void };

export function Chat({ token, onSignedOut }: Props) {
  const [lines, setLines] = useState<Line[]>([]);
  const [draft, setDraft] = useState("");
  const [writing, setWriting] = useState<{ step: string; text: string } | null>(null);
  const [problem, setProblem] = useState("");
  const conversationId = useRef<string>(undefined);
  const end = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);

  // The sign-in form has just gone, so the keyboard needs a new place to be.
  useEffect(() => input.current?.focus(), []);

  useEffect(() => {
    end.current?.scrollIntoView({ block: "end" });
    // oxlint-disable-next-line react/exhaustive-effect-dependencies -- scroll when these change
  }, [lines, writing, problem]);

  async function send(text: string) {
    const message = text.trim();
    if (!message || writing) return;
    setLines((all) => [...all, { id: all.length, from: "customer", text: message }]);
    setDraft("");
    setProblem("");
    setWriting({ step: "Reading your message", text: "" });
    try {
      const reply = await sendMessage(token, message, conversationId.current, ({ kind, value }) =>
        setWriting((now) => {
          const { step, text: soFar } = now ?? { step: "", text: "" };
          if (kind === "text") return { step, text: soFar + value };
          return { step: STEPS[value] ?? step, text: "" };
        }),
      );
      conversationId.current = reply.conversation_id;
      // The finished reply replaces the pieces: only this one is checked.
      const { reply: finished, sources, refunds, remembered } = reply;
      setLines((all) => [
        ...all,
        { id: all.length, from: "store", text: finished, sources, refunds, remembered },
      ]);
    } catch (error) {
      const { status, message: why } = error as ApiError;
      if (status === 401) {
        onSignedOut("Your sign-in has expired. Sign in again.");
        return;
      }
      if (status === 404) conversationId.current = undefined;
      setProblem(
        status === 404
          ? "This chat has ended. Send your message again to start a new one."
          : why,
      );
      // Give the words back, so nobody has to type them again.
      setLines((all) => all.slice(0, -1));
      setDraft(message);
    } finally {
      setWriting(null);
    }
    input.current?.focus();
  }

  function startAgain() {
    conversationId.current = undefined;
    setLines([]);
    setProblem("");
    input.current?.focus();
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    void send(draft);
  }

  function onKeyDown(event: KeyboardEvent) {
    // While choosing a character, as in Japanese or Chinese, Enter does not mean send.
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    void send(draft);
  }

  return (
    <section className="chat" aria-label="Chat">
      <div className="tools">
        <Notes
          token={token}
          replies={lines.filter((line) => line.from === "store").length}
          onSignedOut={onSignedOut}
        />
        {lines.length > 0 && (
          <button
            type="button"
            className="quiet"
            disabled={writing !== null}
            onClick={startAgain}
          >
            New chat
          </button>
        )}
      </div>
      <div className="lines" role="log" aria-busy={writing !== null}>
        {lines.length === 0 && !writing && (
          <div className="welcome">
            <h2>What went wrong, or what do you need?</h2>
            <ul>
              {IDEAS.map((idea) => (
                <li key={idea}>
                  <button type="button" className="quiet" onClick={() => void send(idea)}>
                    {idea}
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}
        {lines.map((line) => (
          <article key={line.id} className={line.from}>
            <span className="who">{line.from === "customer" ? "You" : "GroceryAssist"}</span>
            <p>{line.text}</p>
            {line.refunds?.map((refund) => (
              <Receipt key={refund.refund_id} refund={refund} />
            ))}
            {line.remembered?.map((note) => (
              <p key={note} className="sources">
                Saved for later chats: {note}
              </p>
            ))}
            {line.sources && line.sources.length > 0 && (
              <p className="sources">From our policies: {line.sources.join("; ")}</p>
            )}
          </article>
        ))}
        {writing && (
          <article className="store writing">
            <span className="who">GroceryAssist</span>
            {writing.text ? <p>{writing.text}</p> : <p className="step">{writing.step}…</p>}
          </article>
        )}
        <div ref={end} />
      </div>
      <p role="alert" className="problem">
        {problem}
      </p>
      <form className="composer" onSubmit={submit}>
        <textarea
          ref={input}
          aria-label="Your message"
          placeholder="Write your message"
          rows={2}
          maxLength={2000}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={onKeyDown}
        />
        <button type="submit" disabled={writing !== null || !draft.trim()}>
          Send
        </button>
      </form>
    </section>
  );
}

function Receipt({ refund }: { refund: Refund }) {
  const waiting = refund.status === "waiting";
  return (
    <dl className="receipt">
      <div>
        <dt>Refund</dt>
        <dd>{refund.refund_id}</dd>
      </div>
      <div className="total">
        <dt>Amount</dt>
        <dd>${refund.amount}</dd>
      </div>
      <div>
        <dt>Status</dt>
        <dd className={waiting ? "ticket" : "approved"}>
          {waiting ? "A person will decide" : "Approved"}
        </dd>
      </div>
    </dl>
  );
}
