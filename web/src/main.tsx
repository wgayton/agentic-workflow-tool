/** Browser entry point. */

import { createRoot } from "react-dom/client";

import { App } from "./App";

const container = document.getElementById("root");
if (!container) {
  throw new Error("Missing #root element: cannot mount the dispatch board");
}

createRoot(container).render(<App />);