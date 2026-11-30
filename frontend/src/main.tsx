import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "./App";
import "./styles/tokens.css";
import "./styles/global.css";
import "./styles/app.css";
import "./components/TopBar.css"; // .wordmark / .tenant-code are shared by auth + platform screens

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
