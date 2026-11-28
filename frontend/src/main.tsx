import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import { useSession } from "./hooks/useSession";
import { LoginPage } from "./pages/LoginPage";
import { StatusPage } from "./pages/StatusPage";

function App() {
  const { state, signIn, signOut } = useSession();
  if (state.status === "loading") return <p className="p-6 text-sm text-slate-600">Loading…</p>;
  if (state.status === "anonymous") return <LoginPage onSignIn={signIn} />;
  return <StatusPage session={state.session} onSignOut={() => void signOut()} />;
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
