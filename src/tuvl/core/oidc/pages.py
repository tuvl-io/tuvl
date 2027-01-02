"""The provider's own pages: sign in, forgot password, an error that cannot go back to the client, signed out.

Server-rendered with every value escaped, no script, and a strict Content-Security-Policy. The tuvl theme
follows the system's light or dark setting.
"""

from __future__ import annotations

from html import escape
from urllib.parse import urlsplit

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
.help{margin:20px 0 0;text-align:center;font-size:13px;color:var(--muted)}.help a{color:inherit}
.foot{margin-top:28px;padding-top:16px;border-top:1px solid var(--line);text-align:center;font-size:12px;
color:var(--muted);letter-spacing:.02em}.foot a{color:inherit}
@media (prefers-reduced-motion:reduce){*{transition:none!important}}
"""

#: no script, nothing from elsewhere, never framed
_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; "
    "frame-ancestors 'none'; base-uri 'none'"
)


def page(
    title: str, body: str, *, status: int = 200, has_form: bool = False, own_form: bool = False
) -> HTMLResponse:
    # Browsers apply form-action to every redirect that follows the form's POST: back to the application, then
    # wherever it sends the browser next. Those origins are not known here, so the sign-in page sets none.
    # A form that is answered here (*own_form*) may post to this origin only.
    csp = (
        f"{_CSP}; form-action 'self'"
        if own_form
        else _CSP
        if has_form
        else f"{_CSP}; form-action 'none'"
    )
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


def help_link(url: str) -> str | None:
    """*url* when a page may link to it: https, a host, nothing else in front of the host."""
    if not url or len(url) > 500 or any(c.isspace() or ord(c) < 32 for c in url):
        return None
    try:
        parts = urlsplit(url)
        host, _ = parts.hostname, parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or not host or parts.username is not None:
        return None
    return url


def check_help_line() -> None:
    """``RuntimeError`` when ``TUVL_OIDC_HELP_URL`` is set to something the sign-in page will not link to."""
    url = settings.tuvl_oidc_help_url.strip()
    if url and help_link(url) is None:
        raise RuntimeError("TUVL_OIDC_HELP_URL must be an https:// address")


def _help_line() -> str:
    text = settings.tuvl_oidc_help_text.strip()[:300]
    url = help_link(settings.tuvl_oidc_help_url.strip())
    if url:
        label = escape(text or "Help")
        return (
            f'<p class="help"><a href="{escape(url)}" target="_blank" '
            f'rel="noopener noreferrer">{label}</a></p>'
        )
    return f'<p class="help">{escape(text)}</p>' if text else ""


def login_page(
    *,
    request_fields: dict[str, str],
    csrf: str,
    client_name: str,
    email: str = "",
    error: str | None = None,
    providers: list[tuple[str, str]] = (),  # type: ignore[assignment]
    status: int = 200,
    forgot: str | None = None,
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
</form>{_forgot_line(forgot)}{others}{_help_line()}"""
    return page(f"Sign in to continue to {client_name}", body, status=status, has_form=True)


def _forgot_line(href: str | None) -> str:
    return f'<p class="help"><a href="{escape(href)}">Forgot password?</a></p>' if href else ""


def _sign_in_line(href: str | None) -> str:
    return f'<a class="alt" href="{escape(href)}">Back to sign-in</a>' if href else ""


def forgot_page(
    *,
    request_fields: dict[str, str],
    csrf: str,
    sign_in: str | None,
    error: str | None = None,
    status: int = 200,
) -> HTMLResponse:
    """Ask for a link to set a new password. *request_fields* is the sign-in the person came from, kept
    to take them back to it; nothing they type is shown again."""
    hidden = "".join(
        f'<input type="hidden" name="{escape(k)}" value="{escape(v)}">'
        for k, v in request_fields.items()
    )
    alert = f'<div class="error" role="alert">{escape(error)}</div>' if error else ""
    body = f"""{alert}
<form method="post" action="/oidc/forgot" autocomplete="on">
<input type="hidden" name="csrf" value="{escape(csrf)}">{hidden}
<label for="email">Email</label>
<input id="email" name="email" type="email" autocomplete="username" required autofocus>
<button type="submit">Send me a link</button>
</form>{_sign_in_line(sign_in)}{_help_line()}"""
    return page("Set a new password", body, status=status, own_form=True)


#: said after every ask, whoever the address belongs to
FORGOT_SENT = (
    "If this address has an account with a password, a mail with a link to set a new one is on its "
    "way. The link works for one hour. Your present password works until you use it."
)


def forgot_sent_page(*, sign_in: str | None) -> HTMLResponse:
    return page("Check your mail", f"<p>{escape(FORGOT_SENT)}</p>{_sign_in_line(sign_in)}")


def no_access_page(*, client_name: str, email: str, sign_in_again: str) -> HTMLResponse:
    """For a signed-in user the application turns away: who they are signed in as, and a way to sign
    in as someone else."""
    who = f"<p>You are signed in as <b>{escape(email)}</b>.</p>" if email else ""
    body = f"""<p>This account has no access to {escape(client_name)}. Ask the person who manages it there to add you.</p>
{who}<a class="alt" href="{escape(sign_in_again)}">Sign in with another account</a>"""
    return page(f"No access to {client_name}", body, status=403)


def refused_page(message: str, *, sign_in_again: str, status: int) -> HTMLResponse:
    """For a person who left the sign-in page for one of this provider's federation providers and is
    turned away on the way back: why, and the way to the sign-in page."""
    body = f"""<div class="error" role="alert">{escape(message)}</div>
<a class="alt" href="{escape(sign_in_again)}">Back to sign-in</a>"""
    return page("Sign-in was not completed", body, status=status)


def message_page(title: str, message: str, *, status: int = 200) -> HTMLResponse:
    return page(title, f"<p>{escape(message)}</p>", status=status)
