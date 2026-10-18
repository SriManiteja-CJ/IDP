"""Server-rendered sign-in page for the OAuth2 authorization-code flow (bilingual, UAQ theme)."""
from __future__ import annotations

import html


def render_login(params: dict, providers: dict, error: str | None = None, base: str = "") -> str:
    hidden = "".join(
        f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(str(v))}"/>' for k, v in params.items() if v is not None
    )
    ldap_opt = (
        '<label class="opt"><input type="radio" name="provider" value="ldap"/> Enterprise (LDAP / AD) <span>الدخول المؤسسي</span></label>'
        if providers.get("ldap") else ""
    )
    err = f'<div class="err" role="alert">{html.escape(error)}</div>' if error else ""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"/><meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>Sign in · UAQ IDP</title>
<link href="https://fonts.googleapis.com/css2?family=Poppins:wght@400;500;600;700&display=swap" rel="stylesheet">
<style>
:root{{--navy:#1E3A6D;--navy-2:#27508F;--bg:#F6F3F4;--card:#fff;--muted:#6B7280;--line:#E5E7EB;--input:#F3F4F6;--err:#B42318}}
*{{box-sizing:border-box}} body{{margin:0;font-family:Poppins,system-ui,sans-serif;background:var(--bg);color:#111827;min-height:100vh;display:grid;place-items:center;padding:16px}}
.wrap{{width:100%;max-width:440px}}
.hero{{background:linear-gradient(120deg,var(--navy),var(--navy-2));color:#fff;border-radius:20px 20px 0 0;padding:28px 28px 22px}}
.hero small{{opacity:.85;font-size:13px}} .hero h1{{margin:6px 0 0;font-size:24px;font-weight:700}}
.card{{background:var(--card);border-radius:0 0 20px 20px;padding:26px 28px 28px;box-shadow:0 10px 30px rgba(30,58,109,.08)}}
label{{display:block;font-size:13px;color:#374151;margin:14px 0 6px}}
input[type=text],input[type=password]{{width:100%;border:1px solid transparent;background:var(--input);border-radius:10px;padding:13px 14px;font:inherit;font-size:15px}}
input:focus{{outline:none;border-color:var(--navy);background:#fff}}
.opts{{display:flex;flex-direction:column;gap:8px;margin-top:6px}} .opt{{display:flex;align-items:center;gap:8px;font-size:14px;margin:0;cursor:pointer}}
.opt span{{color:var(--muted);font-size:12px;margin-inline-start:auto}}
button{{margin-top:22px;width:100%;background:var(--navy);color:#fff;border:0;border-radius:10px;padding:14px;font:inherit;font-weight:600;font-size:15px;cursor:pointer}}
button:hover{{background:var(--navy-2)}}
.err{{background:#FEF3F2;color:var(--err);border-radius:10px;padding:10px 12px;font-size:14px;margin-bottom:6px}}
.foot{{text-align:center;color:var(--muted);font-size:12px;margin-top:16px}}
</style></head>
<body><main class="wrap">
<div class="hero"><small>Digital Umm Al Quwain · أم القيوين الرقمية</small><h1>Intelligent Document Processing</h1></div>
<form class="card" method="post" action="{html.escape(base)}/oauth2/authorize" autocomplete="on">
{err}{hidden}
<label for="u">Username · اسم المستخدم</label><input id="u" type="text" name="username" required autofocus/>
<label for="p">Password · كلمة المرور</label><input id="p" type="password" name="password" required/>
<label>Sign-in method · طريقة الدخول</label>
<div class="opts"><label class="opt"><input type="radio" name="provider" value="local" checked/> Local account <span>حساب محلي</span></label>{ldap_opt}</div>
<button type="submit">Sign in · تسجيل الدخول</button>
<div class="foot">Protected by OAuth 2.0 · Authorised UAQ staff only</div>
</form></main></body></html>"""
