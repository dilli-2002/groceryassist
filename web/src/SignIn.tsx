import { type FormEvent, useEffect, useState } from "react";

import { hasDemo, type Session, signIn, startDemo } from "./api";

type Props = { notice: string; onSignedIn: (session: Session) => void };

export function SignIn({ notice, onSignedIn }: Props) {
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [problem, setProblem] = useState(notice);
  const [busy, setBusy] = useState(false);
  const [demo, setDemo] = useState(false);

  // If this fails, the ordinary sign-in still works.
  useEffect(() => void hasDemo().then(setDemo, () => {}), []);

  async function enter(open: () => Promise<Session>) {
    setBusy(true);
    setProblem("");
    try {
      onSignedIn(await open());
    } catch (error) {
      setProblem((error as Error).message);
      setBusy(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    void enter(() => signIn(name.trim(), password));
  }

  return (
    <form className="sign-in" onSubmit={submit}>
      <h2>Something wrong with your groceries?</h2>
      <p>Ask about an order, a refund or a product.</p>
      {demo && (
        <div className="demo">
          <button type="button" disabled={busy} onClick={() => void enter(startDemo)}>
            Try the demo
          </button>
          <p className="hint">
            You become a made-up customer with a recent order. Other visitors may get the same one,
            so do not share personal details.
          </p>
        </div>
      )}
      <label>
        Email
        <input
          type="text"
          inputMode="email"
          autoComplete="username"
          autoCapitalize="none"
          spellCheck={false}
          required
          value={name}
          onChange={(event) => setName(event.target.value)}
        />
      </label>
      <label>
        Password
        <input
          type="password"
          autoComplete="current-password"
          required
          value={password}
          onChange={(event) => setPassword(event.target.value)}
        />
      </label>
      <p role="alert" className="problem">
        {problem}
      </p>
      <button type="submit" className={demo ? "quiet" : ""} disabled={busy}>
        {busy ? "Signing in…" : "Sign in"}
      </button>
    </form>
  );
}
