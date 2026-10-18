import {
  Activity, BookOpen, ClipboardCheck, FileSearch, FileStack, FilePlus2, GitBranch, Home, Languages, LayoutGrid, LogOut, Menu, Moon,
  ScrollText, Settings, ShieldCheck, Sun,
} from "lucide-react";
import { ReactNode, useEffect, useState } from "react";
import { NavLink } from "react-router-dom";
import { hasRole, logout, session } from "../lib/auth";
import { useI18n } from "../lib/i18n";

const NAV: { section: string; items: { to: string; label: string; icon: any; roles?: string[] }[] }[] = [
  {
    section: "Operations",
    items: [
      { to: "/", label: "Overview", icon: Home },
      { to: "/applications", label: "Applications", icon: FileStack },
      { to: "/workbench", label: "Officer workbench", icon: ClipboardCheck, roles: ["approver", "reviewer"] },
      { to: "/traces", label: "Agent traces", icon: Activity },
      { to: "/compliance", label: "Compliance", icon: ShieldCheck },
    ],
  },
  {
    section: "Service definitions",
    items: [
      { to: "/services", label: "Service catalogue", icon: LayoutGrid },
      { to: "/doc-types", label: "Document library", icon: BookOpen },
      { to: "/releases", label: "SDF releases", icon: GitBranch, roles: ["sdf_author", "admin"] },
    ],
  },
  {
    section: "Tools",
    items: [
      { to: "/playground", label: "Document AI playground", icon: FileSearch, roles: ["sdf_author", "approver"] },
      { to: "/submit", label: "New application", icon: FilePlus2, roles: ["admin"] },
      { to: "/audit", label: "Audit", icon: ScrollText, roles: ["reviewer", "approver"] },
      { to: "/admin", label: "Administration", icon: Settings, roles: ["admin"] },
    ],
  },
];

export default function Layout({ children }: { children: ReactNode }) {
  const { t, lang, setLang } = useI18n();
  const [wide, setWide] = useState(() => {
    try {
      return localStorage.getItem("uaq-idp-nav") !== "narrow";
    } catch {
      return true;
    }
  });
  const [theme, setTheme] = useState<string>(() => {
    try {
      return localStorage.getItem("uaq-idp-theme") || "light";
    } catch {
      return "light";
    }
  });
  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    try {
      localStorage.setItem("uaq-idp-theme", theme);
      localStorage.setItem("uaq-idp-nav", wide ? "wide" : "narrow");
    } catch {
      /* ignore */
    }
  }, [theme, wide]);
  const u = session()?.user;
  return (
    <div className={`shell ${wide ? "wide" : ""}`}>
      <nav className="sidebar" aria-label="Main">
        <div className="brand">
          <div className="logo">
            <FileSearch size={20} />
          </div>
          <span>UAQ · IDP</span>
        </div>
        <button className="navlink" style={{ background: "transparent", border: 0, font: "inherit", cursor: "pointer" }} onClick={() => setWide(!wide)}
                aria-label="Toggle navigation">
          <Menu size={20} /> <span className="navlabel">Menu</span>
        </button>
        {NAV.map((s) => {
          const items = s.items.filter((i) => !i.roles || hasRole(...i.roles));
          if (!items.length) return null;
          return (
            <div key={s.section}>
              <div className="navsection">{s.section}</div>
              {items.map((i) => (
                <NavLink key={i.to} to={i.to} end={i.to === "/"} className={({ isActive }) => `navlink ${isActive ? "active" : ""}`} title={t(i.label)}>
                  <i.icon size={20} /> <span className="navlabel">{t(i.label)}</span>
                </NavLink>
              ))}
            </div>
          );
        })}
      </nav>
      <div className="main">
        <header className="topbar">
          <div className="org">
            <b>{lang === "ar" ? "حكومة أم القيوين" : "GOVERNMENT OF UMM AL QUWAIN"}</b>
            <span className="muted small">{t("Digital Umm Al Quwain")} · {t("Intelligent Document Processing")}</span>
          </div>
          <div className="spacer" />
          <button className="btn ghost small" onClick={() => setLang(lang === "en" ? "ar" : "en")} title="Language">
            <Languages size={15} /> {lang === "en" ? "العربية" : "English"}
          </button>
          <button className="btn ghost small" onClick={() => setTheme(theme === "dark" ? "light" : "dark")} aria-label="Theme">
            {theme === "dark" ? <Sun size={15} /> : <Moon size={15} />}
          </button>
          {u ? (
            <div className="row" style={{ gap: 8 }}>
              <div style={{ textAlign: "end", lineHeight: 1.2 }}>
                <div style={{ fontWeight: 600 }}>{lang === "ar" && u.name_ar ? u.name_ar : u.name}</div>
                <div className="muted small">{u.roles.join(", ")} · {u.auth_source}</div>
              </div>
              <button className="btn ghost small" onClick={logout} title={t("Sign out")}>
                <LogOut size={15} />
              </button>
            </div>
          ) : null}
        </header>
        <main className="content">{children}</main>
      </div>
    </div>
  );
}
