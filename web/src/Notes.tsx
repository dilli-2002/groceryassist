import { useCallback, useEffect, useState } from "react";

import { ApiError, deleteNote, deleteNotes, myNotes, type Note } from "./api";

type Props = {
  token: string;
  /** Changes after each reply, because the customer may have asked to remember something. */
  replies: number;
  onSignedOut: (why: string) => void;
};

export function Notes({ token, replies, onSignedOut }: Props) {
  const [notes, setNotes] = useState<Note[]>([]);
  const [problem, setProblem] = useState("");

  const explain = useCallback(
    (error: unknown) => {
      const { status, message } = error as ApiError;
      if (status === 401) onSignedOut("Your sign-in has expired. Sign in again.");
      else setProblem(message);
    },
    [onSignedOut],
  );

  useEffect(() => {
    let current = true;
    myNotes(token)
      .then((found) => {
        if (!current) return;
        setNotes(found);
        setProblem("");
      })
      .catch((error: unknown) => current && explain(error));
    return () => {
      current = false;
    };
    // oxlint-disable-next-line react/exhaustive-effect-dependencies -- ask again after a reply
  }, [token, replies, explain]);

  async function remove(action: () => Promise<void>) {
    setProblem("");
    try {
      await action();
    } catch (error) {
      // 404: it is already gone, perhaps because the customer asked for it in the chat.
      if ((error as ApiError).status !== 404) explain(error);
    }
    try {
      setNotes(await myNotes(token));
    } catch (error) {
      explain(error);
    }
  }

  return (
    <details className="notes">
      <summary>What we remember ({notes.length})</summary>
      <output className="problem">{problem}</output>
      {notes.length === 0 ? (
        <p className="hint">Nothing. Ask us to remember something, and it helps in later chats.</p>
      ) : (
        <>
          <ul>
            {notes.map((note) => (
              <li key={note.note_id}>
                <span>{note.text}</span>
                <button
                  type="button"
                  className="quiet"
                  aria-label={`Delete: ${note.text}`}
                  onClick={() => void remove(() => deleteNote(token, note.note_id))}
                >
                  Delete
                </button>
              </li>
            ))}
          </ul>
          {notes.length > 1 && (
            <button
              type="button"
              className="quiet"
              onClick={() => void remove(() => deleteNotes(token))}
            >
              Delete all
            </button>
          )}
        </>
      )}
    </details>
  );
}
