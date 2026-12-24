# ruff: noqa: E501  (styles and page texts)
"""``prospector label``: a small page on this computer that asks a person about one site at a
time. It never shows what the workflow thinks, not even a hint.

Judging a link needs its ``rel`` attribute, which a browser does not show. So every saved page
can be opened as a copy in which each link to another site says what its ``rel`` is. The copy is
plain text and links: no scripts, no pictures, nothing is loaded from the site.
"""

from __future__ import annotations

import html
import json
import re
from urllib.parse import parse_qs, quote, urlsplit

from bs4 import BeautifulSoup, Comment, NavigableString, Tag
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from prospector.accuracy.saved_web import SavedPages
from prospector.accuracy.store import NO_PAGE, Answer, Key
from prospector.crawler.fetcher import FetchedPage
from prospector.crawler.html import safe_urljoin, soup_of
from prospector.dashboard.security import LOCAL_HOSTS
from prospector.domain_utils import try_normalise_domain

SECURITY = {
    "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; "
    "form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "cache-control": "no-store",
}
E = html.escape

CSS = """
:root{color-scheme:light dark;--line:#8884;--dim:#777;--accent:#1f5fd0;--ok:#157347;--no:#b45309}
@media(prefers-color-scheme:dark){:root{--dim:#9a9a9a;--accent:#7aa7ff;--ok:#5fc48d;--no:#f0a94a}}
*{box-sizing:border-box}
body{font:16px/1.55 system-ui,sans-serif;max-width:860px;margin:0 auto;padding:24px 20px 80px}
h1{font-size:26px;margin:4px 0 2px;overflow-wrap:anywhere}h2{font-size:16px;margin:26px 0 6px}
p{margin:6px 0}.dim{color:var(--dim)}a{color:var(--accent);overflow-wrap:anywhere}
.bar{height:6px;border-radius:3px;background:var(--line);margin:8px 0 18px}
.bar i{display:block;height:100%;border-radius:3px;background:var(--accent)}
ul.links{list-style:none;padding:0;margin:0}ul.links li{padding:7px 0;border-top:1px solid var(--line)}
ul.links li:first-child{border-top:0}
label.pick{display:block;padding:8px 10px;border:1px solid var(--line);border-radius:8px;margin:6px 0;cursor:pointer}
label.pick:has(input:checked){border-color:var(--accent);box-shadow:inset 0 0 0 1px var(--accent)}
label.pick small{display:block;color:var(--dim);margin-left:24px;overflow-wrap:anywhere}
input[type=text]{font:inherit;width:100%;padding:8px 10px;border:1px solid var(--line);border-radius:8px;background:transparent;color:inherit}
input:focus-visible,button:focus-visible,a:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
button{font:inherit;padding:10px 18px;border-radius:8px;border:1px solid var(--line);background:transparent;color:inherit;cursor:pointer}
button.main{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:600}
@media(prefers-color-scheme:dark){button.main{color:#111}}
.row{display:flex;gap:10px;flex-wrap:wrap;margin-top:26px;align-items:center}
.error{border:1px solid var(--no);border-radius:8px;padding:10px 12px;margin:14px 0}
fieldset{border:0;padding:0;margin:28px 0 0}legend{padding:0 0 2px;font-weight:600;font-size:16px}
details{margin-top:18px}summary{cursor:pointer}
"""
COPY_CSS = """
nav,header,footer,aside{opacity:.55;border-left:3px solid var(--line);padding-left:10px;margin:12px 0}
.rel{font:600 12px/1 ui-monospace,monospace;padding:2px 5px;border-radius:4px;border:1px solid;white-space:nowrap}
.rel:target{outline:3px solid var(--accent);outline-offset:3px}.rel.yes{color:var(--ok)}.rel.no{color:var(--no)}
.top{border:1px solid var(--line);border-radius:8px;padding:10px 12px;margin-bottom:18px}
"""


def page(title: str, body: str, css: str = "") -> HTMLResponse:
    return HTMLResponse(
        f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{E(title)}</title>'
        f'<meta name="viewport" content="width=device-width"><style>{CSS}{css}</style></head>'
        f"<body>{body}</body></html>",
        headers=SECURITY,
    )


# ------------------------------------------------------------- a copy with marked links

_KEEP_TAGS = {
    "h1", "h2", "h3", "h4", "h5", "h6", "p", "ul", "ol", "li", "a", "strong", "em", "b", "i",
    "blockquote", "table", "thead", "tbody", "tr", "td", "th", "br", "hr", "div", "section",
    "article", "aside", "header", "footer", "nav", "main", "figure", "figcaption", "time",
    "address", "dl", "dt", "dd", "pre", "code",
}  # fmt: skip
_DROP = ("script", "style", "template", "noscript", "svg", "iframe", "form", "object", "head",
         "video", "audio", "canvas", "button", "select", "textarea", "input", "link", "meta")  # fmt: skip


def marked_copy(address: str, source: str, headers: list[tuple[str, str]], domain: str) -> str:
    """Safe text of the page. Each link to another site is followed by its rel attribute."""
    soup = soup_of(source)
    robots = [
        f"{m.get('name')}: {m.get('content')}"
        for m in soup.find_all("meta", attrs={"name": re.compile(r"^(robots|googlebot)$", re.I)})
    ]
    robots += [f"header: {v}" for k, v in headers if k.lower() == "x-robots-tag"]
    for tag in soup.find_all(_DROP):
        tag.decompose()
    for note in soup.find_all(string=lambda s: isinstance(s, Comment)):
        note.extract()
    root = soup.body or soup
    out: list[str] = []
    found: list[str] = []
    _write(root, out, address, domain, found)
    rule = "; ".join(robots) if robots else "nothing"
    top = (
        f'<div class="top"><p><b>Saved copy</b> of {_link(address)}</p>'
        f'<p>Every link to another site shows its rel attribute: <span class="rel yes">no rel'
        f'</span> or <span class="rel no">rel="nofollow"</span>. Menus, side columns and footers '
        f"are paler.</p><p>What the page tells search engines about all its links: "
        f"<b>{E(rule)}</b></p><p>Links to other sites outside menus and footers (click to see them "
        f"in the text): {' '.join(found) or 'none'}</p></div>"
    )
    return top + "".join(out)


def _write(
    node: Tag | BeautifulSoup, out: list[str], base: str, domain: str, found: list[str] | None
) -> None:
    """``found`` collects the links for the list at the top; None inside menus and the like."""
    for child in node.children:
        if isinstance(child, NavigableString):
            out.append(E(str(child)))
        elif isinstance(child, Tag):
            if child.name == "a":
                _write_link(child, out, base, domain, found)
            elif child.name in _KEEP_TAGS:
                out.append(f"<{child.name}>")
                edge = child.name in ("nav", "header", "footer", "aside")
                _write(child, out, base, domain, None if edge else found)
                if child.name not in ("br", "hr"):
                    out.append(f"</{child.name}>")
            else:
                _write(child, out, base, domain, found)


def _write_link(a: Tag, out: list[str], base: str, domain: str, found: list[str] | None) -> None:
    url = safe_urljoin(base, str(a.get("href") or ""))
    text = " ".join(a.get_text(" ").split())[:300] or "(picture)"
    if not url.startswith(("http://", "https://")):
        out.append(E(text))
        return
    out.append(f" {_link(url, text)} ")
    if (target := try_normalise_domain(url)) and target != domain:
        rel = a.get("rel") or []
        words = " ".join(rel) if isinstance(rel, list) else str(rel)
        off = {"nofollow", "sponsored", "ugc"} & set(re.split(r"[\s,;]+", words.lower()))
        badge = f'rel="{words}"' if words else "no rel"
        kind, mark = "no" if off else "yes", ""
        if found is not None and len(found) < 60:
            mark = f' id="link{len(found) + 1}"'
            found.append(
                f'<a href="#link{len(found) + 1}">{E(target)}</a>&nbsp;'
                f'<span class="rel {kind}">{E(badge)}</span>'
            )
        out.append(f'<span class="rel {kind}"{mark}>{E(badge)}</span> ')


def _link(url: str, text: str | None = None) -> str:
    return (
        f'<a href="{E(url)}" target="_blank" rel="noopener noreferrer nofollow">'
        f"{E(text or url)}</a>"
    )


# ------------------------------------------------------------------------ the questions

_LABEL_TEXT = {
    "dofollow": "Dofollow: links in guest articles have no nofollow, sponsored or ugc",
    "nofollow": "Nofollow: they are nofollow, sponsored or ugc",
    "mixed": "Both: for example the author box differs from the article, or articles differ",
    "unknown": "Cannot tell: no guest article to see, and the site does not say it",
}
_PRICE_TEXT = {
    "free": "Free: the site says that it costs nothing",
    "paid": "Paid: the site asks for money or offers sponsored posts for guests",
    "not_stated": "Not stated",
}


def create_label_app(key: Key) -> FastAPI:
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def only_from_here(request: Request, call_next) -> Response:
        host = request.headers.get("host", "")
        if host.rsplit(":", 1)[0].lower() not in LOCAL_HOSTS:
            return Response("Unknown host name.", 400)
        if request.method != "GET" and request.headers.get("origin") != f"http://{host}":
            return Response("This did not come from the label page.", 403)
        return await call_next(request)

    def next_open() -> int | None:
        done = set(key.answers) | set(key.skipped)
        return next((i for i, d in enumerate(key.domains, 1) if d not in done), None)

    @app.get("/")
    def start() -> Response:
        n = next_open()
        if n is None:
            return page("Done", _done(key))
        if not key.answers and not key.skipped:
            return page("Label sites", _intro(len(key.domains)))
        return RedirectResponse(f"/site/{n}")

    @app.get("/site/{n}")
    def site(n: int) -> Response:
        if not 1 <= n <= len(key.domains):
            return RedirectResponse("/")
        return page(f"Site {n}", _form(key, n))

    async def save(n: int, request: Request) -> Response:
        if not 1 <= n <= len(key.domains):
            return RedirectResponse("/", 303)
        domain = key.domains[n - 1]
        sent = parse_qs((await request.body())[:20_000].decode("utf-8", "replace"))
        form = {name: values[-1].strip() for name, values in sent.items()}
        if form.get("skip"):
            key.save_answer(domain, None)
        else:
            chosen = form.get("guest_page", "")
            if chosen == "other":
                chosen = form.get("other_page", "")
            answer = Answer(
                form.get("label", ""),
                chosen,
                form.get("pricing", ""),
                form.get("email", "").lower(),
                form.get("note", "")[:500],
            )
            if (problem := answer.problem()) is not None:
                return page(f"Site {n}", _form(key, n, answer, problem))
            key.save_answer(domain, answer)
        return RedirectResponse(f"/site/{n + 1}" if n < len(key.domains) else "/", 303)

    app.add_api_route("/site/{n}", save, methods=["POST"])

    @app.get("/copy/{n}")
    def copy(n: int, url: str) -> Response:
        if not 1 <= n <= len(key.domains):
            return Response("Not found", 404)
        domain = key.domains[n - 1]
        saved = SavedPages(key.pages(domain))
        entry = saved.index.get(url)
        if entry is None or entry.get("status") != 200:
            return Response("Not found", 404)
        headers = [(k, v) for k, v in entry["headers"]]
        source = FetchedPage(url, url, 200, dict(headers), saved.body(url)).text
        return page("Saved copy", marked_copy(url, source, headers, domain), COPY_CSS)

    return app


def _progress(key: Key) -> str:
    done, total = len(key.answers) + len(key.skipped), len(key.domains)
    width = round(100 * done / total) if total else 0
    return (
        f'<p class="dim">{done} of {total} sites done</p>'
        f'<div class="bar"><i style="width:{width}%"></i></div>'
    )


def _intro(total: int) -> str:
    return f"""<h1>Which links does a guest author get?</h1>
<p>You will see {total} websites, one after the other. For each one, answer four questions. Every
answer is saved at once; you can stop at any time and go on later.</p>
<h2>How to look</h2>
<ul><li>Open the guest-post page. Does the site really invite guest authors there? What does it say
about links and money?</li>
<li>Open some articles by <b>guest authors</b> (not by the site's own people). Next to each one there is
a "copy with marked links": it shows the rel behind every link.</li>
<li>Look at the links in the article and in the box about the author. Ignore menus, footers and
social media buttons.</li></ul>
<h2>Dofollow or nofollow?</h2>
<p><b>no rel</b>, or a rel without the words nofollow, sponsored or ugc: dofollow. With one of these words:
nofollow.</p>
<p class="dim">This page does not show what the tool thinks, on purpose. If you cannot tell, "Cannot tell" is a
good answer.</p>
<form class="row" action="/site/1" method="get"><button class="main">Start</button></form>"""


def _done(key: Key) -> str:
    return f"""<h1>All done, thank you</h1>{_progress(key)}
<p>{len(key.answers)} sites answered, {len(key.skipped)} skipped. Go back to the chat and write
<b>labels done</b>.</p>
<p><a href="/site/1">Look at the answers again</a></p>"""


def _pages_to_show(key: Key, domain: str) -> dict[str, list[str]]:
    path = key.pages(domain) / "show.json"
    if not path.exists():
        return {"home": [f"https://{domain}/"], "guest": [], "articles": []}
    return json.loads(path.read_text(encoding="utf-8"))["pages"]


def _form(key: Key, n: int, given: Answer | None = None, problem: str | None = None) -> str:
    domain = key.domains[n - 1]
    shown = _pages_to_show(key, domain)
    answer = given or key.answers.get(domain) or Answer("", "", "")

    def links(urls: list[str]) -> str:
        rows = "".join(
            f"<li>{_link(u, _short(u))} &nbsp; <a class=dim target=_blank "
            f'href="/copy/{n}?url={quote(u, safe="")}">copy with marked links</a></li>'
            for u in urls
        )
        return f'<ul class="links">{rows}</ul>'

    def pick(name: str, value: str, text: str, current: str) -> str:
        checked = " checked" if value == current else ""
        return (
            f'<label class="pick"><input type="radio" name="{name}" value="{E(value)}"{checked}> '
            f"{text}</label>"
        )

    guest = shown["guest"]
    known = answer.guest_page in (*guest, NO_PAGE, "")
    other = "" if known else answer.guest_page
    choices = "".join(pick("guest_page", u, E(_short(u)), answer.guest_page) for u in guest)
    choices += pick("guest_page", NO_PAGE, "No, there is no such page", answer.guest_page)
    choices += pick("guest_page", "other", "Another page (put its address below)",
                    "" if known else "other")  # fmt: skip
    labels = "".join(pick("label", v, E(t), answer.label) for v, t in _LABEL_TEXT.items())
    prices = "".join(pick("pricing", v, E(t), answer.pricing) for v, t in _PRICE_TEXT.items())
    error = f'<p class="error" role="alert">{E(problem)}</p>' if problem else ""
    guests = (
        links(guest)
        if guest
        else '<p class="dim">None was found. Please look around on the site.</p>'
    )
    articles = links(shown["articles"]) if shown["articles"] else '<p class="dim">None saved.</p>'
    back = f'<a href="/site/{n - 1}">Back</a>' if n > 1 else ""
    return f"""{_progress(key)}<p class="dim">Site {n} of {len(key.domains)}</p>
<h1>{E(domain)}</h1><p>{links(shown["home"])}</p>{error}
<h2>Pages that may be about guest posts</h2>{guests}
<h2>Some articles <span class="dim">(guests or the site's own people: please check)</span></h2>{articles}
<form method="post" action="/site/{n}">
<fieldset><legend>1. Links of guest authors</legend>{labels}</fieldset>
<fieldset><legend>2. Is there a real page that invites guest authors?</legend>{choices}
<input type="text" name="other_page" value="{E(other)}" placeholder="https://..." aria-label="Address of another page"></fieldset>
<fieldset><legend>3. Price of a guest post</legend>{prices}</fieldset>
<h2><label for="email">4. Best e-mail address for guest posts</label></h2>
<input type="text" id="email" name="email" value="{E(answer.email)}" placeholder="Leave empty if there is none">
<details{" open" if answer.note else ""}><summary>Add a note</summary>
<input type="text" name="note" value="{E(answer.note)}" aria-label="Note"></details>
<div class="row"><button class="main">Save and next</button>
<button name="skip" value="1">Skip: site is broken or I cannot tell anything</button>{back}</div></form>"""


def _short(url: str) -> str:
    parts = urlsplit(url)
    return (parts.netloc + parts.path + (f"?{parts.query}" if parts.query else ""))[:120]
