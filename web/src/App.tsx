import { useCallback, useState } from "react";

import type { Session } from "./api";
import { Chat } from "./Chat";
import { SignIn } from "./SignIn";
import { Staff } from "./Staff";

export function App() {
  // Only in memory: closing or reloading the page signs out, and nothing is left behind.
  const [session, setSession] = useState<Session | null>(null);
  const [notice, setNotice] = useState("");

  const signOut = useCallback((why = "") => {
    setSession(null);
    setNotice(why);
  }, []);

  return (
    <>
      <header>
        <h1 className="ticket">GroceryAssist</h1>
        {session && (
          <button type="button" className="quiet" onClick={() => signOut()}>
            Sign out
          </button>
        )}
      </header>
      <main>
        {!session && <SignIn notice={notice} onSignedIn={setSession} />}
        {session?.role === "customer" && <Chat token={session.token} onSignedOut={signOut} />}
        {session?.role === "staff" && <Staff token={session.token} onSignedOut={signOut} />}
      </main>
      <footer>A demo store with made-up customers. No real money moves.</footer>
    </>
  );
}
