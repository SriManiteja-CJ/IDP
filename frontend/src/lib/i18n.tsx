import { createContext, ReactNode, useContext, useEffect, useState } from "react";

// NFR-006: native Arabic (RTL) and English (LTR) UI.
const AR: Record<string, string> = {
  Overview: "نظرة عامة",
  Applications: "الطلبات",
  "Officer workbench": "منصة الموظف",
  "Agent traces": "تتبع الوكلاء",
  Compliance: "الامتثال",
  "Service catalogue": "دليل الخدمات",
  "Document library": "مكتبة المستندات",
  "SDF releases": "إصدارات التعريفات",
  "Document AI playground": "تجربة تحليل المستندات",
  "New application": "طلب جديد",
  Audit: "سجل التدقيق",
  Administration: "الإدارة",
  "Sign out": "تسجيل الخروج",
  Search: "بحث",
  Decision: "القرار",
  Status: "الحالة",
  Service: "الخدمة",
  Applicant: "مقدم الطلب",
  Submitted: "تاريخ التقديم",
  Approve: "موافقة",
  Return: "إعادة",
  Reject: "رفض",
  Refer: "إحالة",
  "Intelligent Document Processing": "المعالجة الذكية للمستندات",
  "Digital Umm Al Quwain": "أم القيوين الرقمية",
  Documents: "المستندات",
  Rules: "القواعد",
  "Agent flow": "مسار الوكلاء",
  "Evidence ledger": "سجل الأدلة",
  Timeline: "التسلسل الزمني",
  Confirm: "تأكيد",
  Override: "تجاوز",
  "Request information": "طلب معلومات",
  Reason: "السبب",
  Messages: "الرسائل",
};

type Lang = "en" | "ar";
const Ctx = createContext<{ lang: Lang; setLang: (l: Lang) => void; t: (s: string) => string }>({
  lang: "en",
  setLang: () => {},
  t: (s) => s,
});

export function I18nProvider({ children }: { children: ReactNode }) {
  const [lang, setLang] = useState<Lang>(() => {
    try {
      return (localStorage.getItem("uaq-idp-lang") as Lang) || "en";
    } catch {
      return "en";
    }
  });
  useEffect(() => {
    document.documentElement.lang = lang;
    document.documentElement.dir = lang === "ar" ? "rtl" : "ltr";
    try {
      localStorage.setItem("uaq-idp-lang", lang);
    } catch {
      /* storage unavailable */
    }
  }, [lang]);
  const t = (s: string) => (lang === "ar" ? AR[s] ?? s : s);
  return <Ctx.Provider value={{ lang, setLang, t }}>{children}</Ctx.Provider>;
}

export const useI18n = () => useContext(Ctx);
