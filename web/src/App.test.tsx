/** The whole page, with a pretend API. */

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, test, vi } from "vitest";

import { App } from "./App";

type Call = { path: string; body: unknown; token: string | null };
type Handler = (call: Call) => Response | Promise<Response>;

let calls: Call[];
let handlers: Record<string, Handler>;

const json = (body: unknown, status = 200) => Response.json(body, { status });

/** A reply that arrives in these parts. */
function parts(...pieces: string[]): Response {
  const encoder = new TextEncoder();
  return new Response(
    new ReadableStream({
      start(controller) {
        for (const piece of pieces) controller.enqueue(encoder.encode(piece));
        controller.close();
      },
    }),
  );
}

const event = (name: string, data: unknown) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`;

const done = (reply: string, more = {}) =>
  event("done", { conversation_id: "c1", reply, sources: [], refunds: [], ...more });

beforeEach(() => {
  calls = [];
  handlers = {
    "/v1/sign-in": ({ body }) => {
      const role = (body as string).includes("username=staff") ? "staff" : "customer";
      return json({ access_token: "token-1", role });
    },
    "/v1/demo": () => json({ available: false }),
  };
  vi.stubGlobal("fetch", async (path: string, options: RequestInit) => {
    const text = options.body?.toString() ?? "";
    const call = {
      path,
      body: text.startsWith("{") ? JSON.parse(text) : text,
      token: new Headers(options.headers).get("Authorization"),
    };
    if (path !== "/v1/demo") calls.push(call); // asked every time the page opens
    const handler = handlers[path];
    if (!handler) throw new Error(`unexpected request: ${path}`);
    return handler(call);
  });
});

async function open(name = "a@example.com") {
  const user = userEvent.setup();
  render(<App />);
  await user.type(screen.getByLabelText("Email"), name);
  await user.type(screen.getByLabelText("Password"), "secret-1");
  await user.click(screen.getByRole("button", { name: "Sign in" }));
  return user;
}

const box = () => screen.findByLabelText<HTMLTextAreaElement>("Your message");

test("wrong password", async () => {
  handlers["/v1/sign-in"] = () => json({ detail: "Wrong name or password." }, 401);
  await open();
  expect((await screen.findByRole("alert")).textContent).toBe("Wrong name or password.");
  expect(screen.queryByLabelText("Your message")).toBeNull();
});

test("visitors can try the demo without a password", async () => {
  let started = false;
  handlers["/v1/demo"] = () => json({ available: true });
  const user = userEvent.setup();
  render(<App />);
  const button = await screen.findByRole("button", { name: "Try the demo" });
  handlers["/v1/demo"] = () => {
    started = true;
    return json({ access_token: "token-2", role: "customer" });
  };
  await user.click(button);
  await box();
  expect(started).toBe(true);
});

test("no demo button when there is no demo, or it cannot be checked", async () => {
  for (const answer of [json({ available: false }), json({}, 503)]) {
    handlers["/v1/demo"] = () => answer;
    const { unmount } = render(<App />);
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(screen.queryByRole("button", { name: "Try the demo" })).toBeNull();
    screen.getByLabelText("Password");
    unmount();
  }
});

test("chats, and continues the same chat", async () => {
  const user = await open();
  expect(document.activeElement).toBe(await box());
  handlers["/v1/chat/stream"] = () => {
    const text = done("Late: you get $4.44.", { sources: ["Refunds: Late deliveries"] });
    // Cut in the middle of an event, as a slow network does.
    return parts(event("tool", { value: "my_orders" }), text.slice(0, 30), text.slice(30));
  };
  await user.type(await box(), "my order was late{Enter}");
  await screen.findByText("Late: you get $4.44.");
  screen.getByText("From our policies: Refunds: Late deliveries");
  await user.type(await box(), "thanks{Enter}");
  await screen.findByText("thanks");

  const [, first, second] = calls;
  expect(first).toEqual({
    path: "/v1/chat/stream",
    body: { message: "my order was late" },
    token: "Bearer token-1",
  });
  expect(second?.body).toEqual({ message: "thanks", conversation_id: "c1" });
});

test("shows the steps and text while writing, then only the checked reply", async () => {
  const user = await open();
  let send: (text: string) => void = () => {};
  handlers["/v1/chat/stream"] = () =>
    new Response(
      new ReadableStream({
        start(controller) {
          send = (text) => controller.enqueue(new TextEncoder().encode(text));
        },
      }),
    );
  await user.type(await box(), "refund it{Enter}");
  send(event("tool", { value: "request_refund" }));
  await screen.findByText("Requesting your refund…");
  send(event("text", { value: "Your refund " }) + event("text", { value: "is approved!" }));
  await screen.findByText("Your refund is approved!");
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Send" }).disabled).toBe(true);
  send(event("restart", { value: "" }));
  await screen.findByText("Requesting your refund…");
  send(event("text", { value: "Your refund is approved!" }));
  await screen.findByText("Your refund is approved!");
  send(done("Sorry, that is not possible."));
  await screen.findByText("Sorry, that is not possible.");
  expect(screen.queryByText("Your refund is approved!")).toBeNull();
});

test("receipts show what was really saved", async () => {
  const user = await open();
  const refunds = [
    { refund_id: 7, amount: "6.40", status: "paid" },
    { refund_id: 8, amount: "50.00", status: "waiting" },
  ];
  handlers["/v1/chat/stream"] = () => parts(done("Here you go.", { refunds }));
  await user.type(await box(), "refund{Enter}");
  expect((await screen.findByText("$6.40")).closest("dl")?.textContent).toContain("Approved");
  expect(screen.getByText("$50.00").closest("dl")?.textContent).toContain("A person will decide");
});

test("a reply cannot add code or links to the page", async () => {
  const user = await open();
  const attack = '<img src=x onerror="alert(1)"> [free](https://evil.example)';
  handlers["/v1/chat/stream"] = () => parts(done(attack));
  await user.type(await box(), "hi{Enter}");
  await screen.findByText(attack);
  expect(document.querySelector("img, a")).toBeNull();
});

test.each([
  ["busy", () => json({ detail: "Too many requests." }, 429), "Too many requests."],
  ["an error halfway", () => parts(event("error", { detail: "Busy." })), "Busy."],
  ["cut off", () => parts(event("text", { value: "You" })), "A refund may already be saved"],
  ["offline", () => Promise.reject(new TypeError("failed")), "Cannot reach the store"],
  ["an ended chat", () => json({ detail: "x" }, 404), "This chat has ended"],
])("problem: %s", async (_, handler, expected) => {
  const user = await open();
  handlers["/v1/chat/stream"] = handler;
  await user.type(await box(), "hello there{Enter}");
  await vi.waitFor(() => expect(screen.getByRole("alert").textContent).toContain(expected));
  // Nothing has to be typed again.
  expect((await box()).value).toBe("hello there");
});

test("an expired sign-in goes back to the start", async () => {
  const user = await open();
  handlers["/v1/chat/stream"] = () => json({ detail: "Sign in again." }, 401);
  await user.type(await box(), "hi{Enter}");
  await screen.findByText("Your sign-in has expired. Sign in again.");
  screen.getByLabelText("Password");
});

test("staff confirm before a decision is saved", async () => {
  const refund = {
    refund_id: 8,
    order_id: 7,
    amount: "50.00",
    reason: "damaged_item",
    message: "All off",
    requested_at: "2026-12-01T08:00:00Z",
  };
  let waiting = [refund, { ...refund, refund_id: 9, amount: "61.00" }];
  handlers["/v1/refunds/waiting"] = () => json(waiting);
  handlers["/v1/refunds/8/decision"] = () => {
    waiting = waiting.slice(1);
    return json({ refund_id: 8, status: "declined" });
  };
  const user = await open("staff");
  const item = (await screen.findByText("$50.00")).closest("article")!;
  expect(item.textContent).toContain("1 Dec 2026, 7:00"); // store time, not UTC
  await user.click(within(item).getByRole("button", { name: "Approve" }));
  await user.click(within(item).getByRole("button", { name: "Go back" }));
  await user.click(within(item).getByRole("button", { name: "Decline" }));
  expect(calls.some((call) => call.path.endsWith("decision"))).toBe(false);

  await user.click(within(item).getByRole("button", { name: "Yes, decline $50.00" }));
  await screen.findByText("Refund 8 for $50.00 is declined.");
  expect(calls.find((call) => call.path.endsWith("decision"))?.body).toEqual({
    decision: "decline",
  });
  await vi.waitFor(() => expect(screen.queryByText("$50.00")).toBeNull());
  screen.getByText("$61.00");
});

test("staff hear when a colleague was faster", async () => {
  const refund = { refund_id: 8, order_id: 7, amount: "50.00", reason: "damaged_item" };
  const full = { ...refund, message: "Off", requested_at: "2026-12-01T08:00:00Z" };
  handlers["/v1/refunds/waiting"] = () => json([full]);
  handlers["/v1/refunds/8/decision"] = () => {
    handlers["/v1/refunds/waiting"] = () => json([]);
    return json({ detail: "Refund 8 is not waiting for a decision." }, 409);
  };
  const user = await open("staff");
  await user.click(await screen.findByRole("button", { name: "Approve" }));
  await user.click(screen.getByRole("button", { name: "Yes, approve $50.00" }));
  await screen.findByText("Refund 8 is not waiting for a decision.");
  await screen.findByText(/Nothing is waiting/);
});
