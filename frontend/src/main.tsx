import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import { useSession } from "./hooks/useSession";
import { ConsentPage } from "./pages/ConsentPage";
import { CustomerPage } from "./pages/CustomerPage";
import { LoginPage } from "./pages/LoginPage";
import { StatusPage } from "./pages/StatusPage";

const CONSENT_PATH = /^\/consent\/([0-9a-f-]{36})$/;

function Root() {
  const path = window.location.pathname;
  const consent = CONSENT_PATH.exec(path);
  if (consent) return <ConsentPage consentId={consent[1]} />;
  if (path === "/customer") return <CustomerPage />;
  return <App />;
}

function App() {
  const { state, signIn, signOut } = useSession();
  if (state.status === "loading") return <p className="p-6 text-sm text-slate-600">Loading…</p>;
  if (state.status === "anonymous") return <LoginPage onSignIn={signIn} />;
  return <StatusPage session={state.session} onSignOut={() => void signOut()} />;
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Root />
  </StrictMode>,
);
