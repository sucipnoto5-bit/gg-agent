import React from "react";
import ReactDOM from "react-dom/client";
import { I18nProvider } from "./i18n";
import "./styles/index.css";
import "./i18n/i18n.css";
import App from "./App";

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <I18nProvider>
      <App />
    </I18nProvider>
  </React.StrictMode>,
);
