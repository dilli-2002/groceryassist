/** Everything the page asks the API. The types match src/groceryassist/api.py. */

export type Session = { token: string; role: "customer" | "staff" };

export type Refund = { refund_id: number; amount: string; status: "paid" | "waiting" };

export type Reply = {
  conversation_id: string;
  reply: string;
  sources: string[];
  refunds: Refund[];
  remembered: string[];
};

export type Note = { note_id: number; text: string };

export type WaitingRefund = {
  refund_id: number;
  order_id: number;
  amount: string;
  reason: string;
  message: string;
  requested_at: string;
};

export type Decision = "approve" | "decline";

/** What happens while the reply is written. "restart" means: forget the text so far. */
export type Progress = { kind: "tool" | "text" | "restart"; value: string };

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

const OFFLINE = "Cannot reach the store. Check your connection and try again.";
const CUT_OFF =
  "The connection was lost before the reply was finished. A refund may already be saved, " +
  "so ask about your order before you request it again.";

async function request(path: string, options: RequestInit = {}, token?: string): Promise<Response> {
  const headers = new Headers(options.headers);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (typeof options.body === "string") headers.set("Content-Type", "application/json");
  let response: Response;
  try {
    response = await fetch(path, { ...options, headers });
  } catch {
    throw new ApiError(0, OFFLINE);
  }
  if (response.ok) return response;
  const body: unknown = await response.json().catch(() => null);
  const detail = body && typeof body === "object" && "detail" in body ? body.detail : null;
  throw new ApiError(
    response.status,
    typeof detail === "string" ? detail : "Something went wrong. Try again.",
  );
}

export async function signIn(name: string, password: string): Promise<Session> {
  const body = new URLSearchParams({ username: name, password });
  const response = await request("/v1/sign-in", { method: "POST", body });
  const { access_token, role } = await response.json();
  return { token: access_token, role };
}

export async function hasDemo(): Promise<boolean> {
  return (await (await request("/v1/demo")).json()).available;
}

export async function startDemo(): Promise<Session> {
  const { access_token, role } = await (await request("/v1/demo", { method: "POST" })).json();
  return { token: access_token, role };
}

export async function sendMessage(
  token: string,
  message: string,
  conversationId: string | undefined,
  onProgress: (progress: Progress) => void,
): Promise<Reply> {
  const response = await request(
    "/v1/chat/stream",
    { method: "POST", body: JSON.stringify({ message, conversation_id: conversationId }) },
    token,
  );
  if (!response.body) throw new ApiError(0, CUT_OFF);
  for await (const { name, data } of readEvents(response.body)) {
    if (name === "done") return data as Reply;
    if (name === "error") throw new ApiError(503, (data as { detail: string }).detail);
    if (name === "tool" || name === "text" || name === "restart") {
      onProgress({ kind: name, value: (data as { value: string }).value });
    }
  }
  throw new ApiError(0, CUT_OFF);
}

/** Read server-sent events. One event can arrive in several parts, and one part can hold several. */
export async function* readEvents(
  body: ReadableStream<Uint8Array>,
): AsyncGenerator<{ name: string; data: unknown }> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let waiting = "";
  try {
    while (true) {
      const { done, value } = await reader.read().catch(() => {
        throw new ApiError(0, CUT_OFF);
      });
      if (done) return;
      waiting += decoder.decode(value, { stream: true });
      const events = waiting.split("\n\n");
      waiting = events.pop() ?? "";
      for (const event of events) {
        const fields = new Map(
          event.split("\n").map((line) => {
            const colon = line.indexOf(": ");
            return [line.slice(0, colon), line.slice(colon + 2)];
          }),
        );
        yield { name: fields.get("event") ?? "", data: JSON.parse(fields.get("data") ?? "null") };
      }
    }
  } finally {
    reader.cancel().catch(() => {});
  }
}

export async function waitingRefunds(token: string): Promise<WaitingRefund[]> {
  return (await request("/v1/refunds/waiting", {}, token)).json();
}

export async function decide(token: string, refundId: number, decision: Decision): Promise<void> {
  const body = JSON.stringify({ decision });
  await request(`/v1/refunds/${refundId}/decision`, { method: "POST", body }, token);
}

export async function myNotes(token: string): Promise<Note[]> {
  return (await request("/v1/notes", {}, token)).json();
}

export async function deleteNote(token: string, noteId: number): Promise<void> {
  await request(`/v1/notes/${noteId}`, { method: "DELETE" }, token);
}

export async function deleteNotes(token: string): Promise<void> {
  await request("/v1/notes", { method: "DELETE" }, token);
}
