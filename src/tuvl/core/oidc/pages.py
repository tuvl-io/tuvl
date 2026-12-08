"""The provider's own pages: sign in, an error that cannot go back to the client, signed out.

Server-rendered with every value escaped, no script, and a strict Content-Security-Policy. The tuvl theme
follows the system's light or dark setting.
"""

from __future__ import annotations

from html import escape

from fastapi.responses import HTMLResponse

from tuvl.core.config import settings

_CSS = """
:root{color-scheme:light dark;--bg:#f5f6f8;--card:#fff;--ink:#09090b;--ink-2:#3f3f46;--muted:#71717a;
--line:#e4e4e7;--accent:#0e7490;--accent-hover:#0891b2;--accent-ink:#fff;--danger:#b91c1c;--danger-soft:#fef2f2}
@media (prefers-color-scheme:dark){:root{--bg:#09090b;--card:#111113;--ink:#fafafa;--ink-2:#d4d4d8;
--muted:#a1a1aa;--line:#27272a;--accent:#0e7490;--accent-hover:#0891b2;--danger:#fca5a5;--danger-soft:#2a1215}}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--ink);
font:15px/1.5 Geist,ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;padding:24px}
.mono{font-family:"Geist Mono",ui-monospace,SFMono-Regular,Menlo,monospace}
.card{width:100%;max-width:440px;background:var(--card);border:1px solid var(--line);border-radius:14px;
box-shadow:0 10px 30px rgba(0,0,0,.06);padding:32px}
.brand{text-align:center;margin-bottom:24px}.brand b{font-size:22px;letter-spacing:-.02em}
.brand p{margin:4px 0 0;color:var(--muted);font-size:14px}
label{display:block;font-size:13px;font-weight:600;color:var(--ink-2);margin:16px 0 6px}
input{width:100%;height:40px;border:1px solid var(--line);border-radius:10px;padding:0 12px;font:inherit;
background:transparent;color:var(--ink)}
input:focus,button:focus-visible,a:focus-visible{outline:2px solid var(--accent-hover);outline-offset:2px}
button{width:100%;height:40px;margin-top:24px;border:0;border-radius:10px;background:var(--accent);
color:var(--accent-ink);font:inherit;font-weight:600;cursor:pointer}button:hover{background:var(--accent-hover)}
.alt{display:block;text-align:center;margin-top:10px;height:40px;line-height:38px;border:1px solid var(--line);
border-radius:10px;color:var(--ink);text-decoration:none}.alt:hover{border-color:var(--muted)}
.or{display:flex;gap:12px;align-items:center;color:var(--muted);font-size:13px;margin:20px 0 6px}
.or:before,.or:after{content:"";flex:1;border-top:1px solid var(--line)}
.error{background:var(--danger-soft);color:var(--danger);border-radius:10px;padding:10px 12px;font-size:14px;
margin-top:12px}
.foot{margin-top:28px;padding-top:16px;border-top:1px solid var(--line);text-align:center;font-size:12px;
color:var(--muted);letter-spacing:.02em}.foot a{color:inherit}
@media (prefers-reduced-motion:reduce){*{transition:none!important}}
"""

#: no script, nothing from elsewhere, never framed
_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; "
    "frame-ancestors 'none'; base-uri 'none'"
)


def page(title: str, body: str, *, status: int = 200, has_form: bool = False) -> HTMLResponse:
    # Browsers apply form-action to every redirect that follows the form's POST: back to the application, then
    # wherever it sends the browser next. Those origins are not known here, so the sign-in page sets none.
    csp = _CSP if has_form else f"{_CSP}; form-action 'none'"
    html = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>{escape(title)} · {escape(settings.app_name)}</title><style>{_CSS}</style></head>
<body><main class="card">
<div class="brand"><b>{escape(settings.app_name)}</b><p>{escape(title)}</p></div>
{body}
<div class="foot mono">Built on <a href="https://tuvl.io" target="_blank" rel="noopener noreferrer">tuvl.io</a></div>
</main></body></html>"""
    return HTMLResponse(
        html,
        status_code=status,
        headers={
            "Content-Security-Policy": csp,
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


def login_page(
    *,
    request_fields: dict[str, str],
    csrf: str,
    client_name: str,
    email: str = "",
    error: str | None = None,
    providers: list[tuple[str, str]] = (),  # type: ignore[assignment]
    status: int = 200,
) -> HTMLResponse:
    hidden = "".join(
        f'<input type="hidden" name="{escape(k)}" value="{escape(v)}">'
        for k, v in request_fields.items()
    )
    alert = f'<div class="error" role="alert">{escape(error)}</div>' if error else ""
    others = ""
    if providers:
        links = "".join(
            f'<a class="alt" href="{escape(href)}">Continue with {escape(label)}</a>'
            for label, href in providers
        )
        others = f'<div class="or">or</div>{links}'
    body = f"""{alert}
<form method="post" action="/oidc/login" autocomplete="on">
<input type="hidden" name="csrf" value="{escape(csrf)}">{hidden}
<label for="email">Email</label>
<input id="email" name="email" type="email" autocomplete="username" required autofocus value="{escape(email)}">
<label for="password">Password</label>
<input id="password" name="password" type="password" autocomplete="current-password" required>
<button type="submit">Sign in</button>
</form>{others}"""
    return page(f"Sign in to continue to {client_name}", body, status=status, has_form=True)


def message_page(title: str, message: str, *, status: int = 200) -> HTMLResponse:
    return page(title, f"<p>{escape(message)}</p>", status=status)
