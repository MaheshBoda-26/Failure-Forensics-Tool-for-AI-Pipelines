import React from "react";
import { createRoot } from "react-dom/client";

import { Panel } from "./Panel";
import "./panel.css";

const container = document.getElementById("root");
if (!container) throw new Error("Panel root element is missing");

createRoot(container).render(
  <React.StrictMode>
    <Panel />
  </React.StrictMode>,
);
