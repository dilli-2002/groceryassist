import { type FormEvent, useState } from "react";

import { type Session, signIn } from "./api";

type Props = { notice: string; onSignedIn: (session: Session) => void };

export function SignIn({ notice, onSignedIn }: Props) {
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [problem, setProblem] = useState(notice);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setProblem("");
    try {
      onSignedIn(await signIn(name.trim(), password));
    } catch (error) {
      setProblem((error as Error).message);
      setBusy(false);
    }
  }

  return (
    <form className="sign-in" onSubmit={submit}>
      <h2>Something wrong with your groceries?</h2>
      <p>Sign in to ask about an order, a refund or a product.</p>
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
      <button type="submit" disabled={busy}>
        {busy ? "Signing in…" : "Sign in"}
      </button>
      <p className="hint">
        Try <code>customer135@example.com</code>, or <code>staff</code> to decide refunds. The test
        passwords are in <code>.env</code>.
      </p>
    </form>
  );
}
