# Learning log

One entry per session, in my own words.

## 2026-12-24: Phase 0, laptop setup

- TODO(human): What does `.wslconfig` do, and why did WSL need a restart?
- TODO(human): What is the difference between a virtual machine and a container?
- TODO(human): Why is `.env` in `.gitignore`?

## 2026-12-25: Phase 1, data pipeline

- TODO(human): Why does the agent get its own read-only database user?
- TODO(human): What does it mean that loading twice is safe (idempotent)?
- TODO(human): Why add up refunds per order before joining them to orders?

## 2026-12-25: Phase 2, policy answers

- TODO(human): What is an embedding, and why did it beat matching words?
- TODO(human): Why does naming a source not prove that an answer is right?
- TODO(human): Why did searching again make the answers worse?

## 2026-12-26: Phase 3, the agent

- TODO(human): Why does code decide refunds, and not the AI?
- TODO(human): Why does the customer number come from the sign-in, and not the message?
- TODO(human): Why can the MCP server check a refund but not request one?

## 2026-12-26: Phase 4, quality and safety

- TODO(human): Why do we keep final questions that we never use while improving the agent?
- TODO(human): If someone tricks the AI, what still protects other customers and the money?
- TODO(human): Why does 99% test coverage not prove that the code is right?

## 2026-12-27: Phase 5, the first release

- TODO(human): Why is the text that appears while the AI writes only a preview?
- TODO(human): How does GitHub notice that a change made the AI's answers worse?
- TODO(human): Why must monitoring never store what a customer wrote?

## 2027-01-02: Phase 6, the cloud

- TODO(human): Why does the live demo run on Render and not on AWS?
- TODO(human): What does Terraform do that clicking in the AWS console does not?
- TODO(human): What does "least privilege" mean for the program that loads store files?

## 2027-01-02: Phase 7, agents and memory

- TODO(human): Why is one agent the default, although we built a team?
- TODO(human): Why does our code, and not the AI, decide when a note may be saved?
- TODO(human): Why do demo visitors not share notes, although they share customers?
