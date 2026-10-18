import React, { useEffect, useState } from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes, useNavigate } from "react-router-dom";
import Layout from "./components/Layout";
import { handleCallback, login, session } from "./lib/auth";
import { I18nProvider } from "./lib/i18n";
import Admin from "./pages/Admin";
import ApplicationDetail from "./pages/ApplicationDetail";
import Applications from "./pages/Applications";
import { Audit, Compliance, Playground, Traces } from "./pages/Operations";
import Overview from "./pages/Overview";
import { DocTypes, Releases, ServiceCatalogue, ServiceDetail } from "./pages/Services";
import Submit from "./pages/Submit";
import Workbench from "./pages/Workbench";
import "./theme.css";

function Callback() {
  const nav = useNavigate();
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    handleCallback().then((to) => nav(to, { replace: true })).catch((e) => setErr(String(e.message ?? e)));
  }, [nav]);
  return <div className="content" style={{ paddingTop: 60 }}>{err ? <div className="err">{err} <button className="btn small" onClick={() => login()}>Sign in again</button></div> : "Signing in…"}</div>;
}

function SignIn() {
  return (
    <div style={{ minHeight: "100vh", display: "grid", placeItems: "center", padding: 16 }}>
      <div style={{ width: "100%", maxWidth: 460 }}>
        <section className="hero" style={{ borderRadius: "22px 22px 0 0" }}>
          <small>Digital Umm Al Quwain · أم القيوين الرقمية</small>
          <h1>Intelligent Document Processing</h1>
        </section>
        <div className="card" style={{ borderRadius: "0 0 22px 22px" }}>
          <p className="muted">Adjudication and document intelligence for UAQ Municipality, Economic Development and Tourism services.
            Sign in with your local account or enterprise directory (LDAP).</p>
          <button className="btn" style={{ width: "100%", justifyContent: "center" }} onClick={() => login(window.location.pathname)}>Sign in · تسجيل الدخول</button>
        </div>
      </div>
    </div>
  );
}

function Guard({ children }: { children: React.ReactNode }) {
  return session() ? <Layout>{children}</Layout> : <SignIn />;
}

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <I18nProvider>
      <BrowserRouter>
        <Routes>
          <Route path="/callback" element={<Callback />} />
          <Route path="/" element={<Guard><Overview /></Guard>} />
          <Route path="/applications" element={<Guard><Applications /></Guard>} />
          <Route path="/applications/:id" element={<Guard><ApplicationDetail /></Guard>} />
          <Route path="/workbench" element={<Guard><Workbench /></Guard>} />
          <Route path="/traces" element={<Guard><Traces /></Guard>} />
          <Route path="/compliance" element={<Guard><Compliance /></Guard>} />
          <Route path="/services" element={<Guard><ServiceCatalogue /></Guard>} />
          <Route path="/services/:id" element={<Guard><ServiceDetail /></Guard>} />
          <Route path="/doc-types" element={<Guard><DocTypes /></Guard>} />
          <Route path="/releases" element={<Guard><Releases /></Guard>} />
          <Route path="/playground" element={<Guard><Playground /></Guard>} />
          <Route path="/submit" element={<Guard><Submit /></Guard>} />
          <Route path="/audit" element={<Guard><Audit /></Guard>} />
          <Route path="/admin" element={<Guard><Admin /></Guard>} />
          <Route path="*" element={<Navigate to="/" />} />
        </Routes>
      </BrowserRouter>
    </I18nProvider>
  </React.StrictMode>,
);
