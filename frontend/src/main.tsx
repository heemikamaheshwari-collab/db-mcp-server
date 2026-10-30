import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { initAuth } from "./auth";
import "./styles.css";

const root = createRoot(document.getElementById("root")!);

initAuth()
  .catch((e) => {
    console.error("Login callback failed", e);
    return null;
  })
  .then((user) => root.render(<StrictMode><App user={user} /></StrictMode>));
