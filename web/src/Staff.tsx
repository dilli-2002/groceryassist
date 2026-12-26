import { useCallback, useEffect, useState } from "react";

import { ApiError, type Decision, decide, type WaitingRefund, waitingRefunds } from "./api";

const REASONS: Record<string, string> = {
  late_delivery: "Late delivery",
  damaged_item: "Damaged item",
  missing_item: "Missing item",
  wrong_item: "Wrong item",
};

const time = new Intl.DateTimeFormat("en-AU", {
  dateStyle: "medium",
  timeStyle: "short",
  timeZone: "Australia/Melbourne",
});

type Props = { token: string; onSignedOut: (why: string) => void };

export function Staff({ token, onSignedOut }: Props) {
  const [refunds, setRefunds] = useState<WaitingRefund[] | null>(null);
  const [news, setNews] = useState("");
  const [problem, setProblem] = useState("");

  const explain = useCallback(
    (error: unknown) => {
      const { status, message } = error as ApiError;
      if (status === 401) onSignedOut("Your sign-in has expired. Sign in again.");
      else setProblem(message);
    },
    [onSignedOut],
  );

  const load = useCallback(async () => {
    try {
      setRefunds(await waitingRefunds(token));
    } catch (error) {
      explain(error);
    }
  }, [token, explain]);

  useEffect(() => {
    // oxlint-disable-next-line react/set-state-in-effect -- it is set after the API answers
    void load();
  }, [load]);

  async function save(refund: WaitingRefund, decision: Decision) {
    setNews("");
    setProblem("");
    try {
      await decide(token, refund.refund_id, decision);
      setNews(
        `Refund ${refund.refund_id} for $${refund.amount} is ${decision === "approve" ? "approved" : "declined"}.`,
      );
    } catch (error) {
      explain(error); // for example, a colleague was faster
    }
    await load();
  }

  return (
    <section className="staff" aria-label="Waiting refunds">
      <div className="heading">
        <h2>Refunds waiting for you</h2>
        <button
          type="button"
          className="quiet"
          onClick={() => {
            setNews("");
            setProblem("");
            void load();
          }}
        >
          Refresh
        </button>
      </div>
      <output>{news}</output>
      <p role="alert" className="problem">
        {problem}
      </p>
      {refunds?.length === 0 && (
        <p>Nothing is waiting. Refunds that need a person appear here.</p>
      )}
      <ul>
        {refunds?.map((refund) => (
          <li key={refund.refund_id}>
            <WaitingItem refund={refund} onDecide={(decision) => save(refund, decision)} />
          </li>
        ))}
      </ul>
    </section>
  );
}

type ItemProps = { refund: WaitingRefund; onDecide: (decision: Decision) => Promise<void> };

function WaitingItem({ refund, onDecide }: ItemProps) {
  // Decisions cannot be undone, so each one takes two clicks.
  const [choice, setChoice] = useState<Decision | null>(null);
  const [busy, setBusy] = useState(false);

  async function confirm() {
    if (!choice) return;
    setBusy(true);
    await onDecide(choice);
    setBusy(false);
    setChoice(null);
  }

  return (
    <article className="waiting">
      <h3>
        <span className="ticket">${refund.amount}</span> {REASONS[refund.reason] ?? refund.reason}
      </h3>
      <p className="facts">
        Order {refund.order_id}. Refund {refund.refund_id}. Asked{" "}
        {time.format(new Date(refund.requested_at))}.
      </p>
      <blockquote>{refund.message}</blockquote>
      {choice ? (
        <div className="choices">
          <button type="button" disabled={busy} onClick={() => void confirm()}>
            Yes, {choice} ${refund.amount}
          </button>
          <button type="button" className="quiet" disabled={busy} onClick={() => setChoice(null)}>
            Go back
          </button>
        </div>
      ) : (
        <div className="choices">
          <button type="button" onClick={() => setChoice("approve")}>
            Approve
          </button>
          <button type="button" className="quiet" onClick={() => setChoice("decline")}>
            Decline
          </button>
        </div>
      )}
    </article>
  );
}
