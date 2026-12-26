import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";

// The test browser cannot scroll.
Element.prototype.scrollIntoView = () => {};

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
