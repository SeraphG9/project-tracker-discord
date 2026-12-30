"""Knowledge base shown inside the app (2026-12-30 user
instruction: not the external browser).

A direct iframe embed is not viable in the Discord Activity:
external origins are blocked without a Developer Portal URL
mapping per host, the KB site may forbid framing, and login
cookies do not survive the Activity iframe. So the backend
fetches the admin-configured KB origin server-side and
returns a sanitized fragment the frontend renders in its own
screen. Same-origin links stay in that view; external links
open externally; small same-origin images are inlined as
data URIs (an <img> cannot carry the session header).

Honest limits: no cookies are forwarded, so login-required
KB pages show their login wall; JavaScript-heavy pages
render as whatever HTML the server sent; forms/search/edit
controls are stripped. The external-open button remains as
the fallback for those cases.

SSRF shape: only the origin an admin configured for this
circle, path-only navigation under it, redirects must stay
on that origin, private/loopback hosts refused, size and
content-type caps, member authentication required."""
from core import *
import drive as drive_mod
import html as _html
import ipaddress
import socket
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse, quote

KB_MAX_BYTES = 512 * 1024
KB_IMG_MAX = 200 * 1024
KB_IMG_COUNT = 10

_TAGS = {
    "article", "section", "div", "span", "header", "footer",
    "main", "aside", "nav", "h1", "h2", "h3", "h4", "h5",
    "h6", "p", "br", "hr", "pre", "code", "blockquote", "ul",
    "ol", "li", "dl", "dt", "dd", "table", "thead", "tbody",
    "tfoot", "tr", "th", "td", "caption", "strong", "em",
    "b", "i", "u", "s", "mark", "small", "sub", "sup", "a",
    "img", "figure", "figcaption", "details", "summary"}
_DROP_CONTENT = {"script", "style", "form", "iframe", "object",
                 "embed", "noscript", "svg", "button", "select",
                 "textarea", "input", "link", "meta", "title",
                 "head"}
_ATTRS = {"id", "class", "title", "alt", "colspan", "rowspan",
          "scope", "open", "width", "height"}


def _kb_base(circle):
    url = drive_mod.knowledge_base_url(circle)
    if not url:
        return None
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return None
    return p


def _host_public(hostname):
    try:
        infos = socket.getaddrinfo(hostname, None)
    except OSError:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_multicast or ip.is_reserved
                or ip.is_unspecified):
            return False
    return bool(infos)


def _fetch(url, max_bytes, types):
    """GET with same-origin redirect guard applied by caller
    via final URL check. Returns (status, content_type, data,
    final_url) or raises ValueError with a short reason."""
    req = urllib.request.Request(url, headers={
        "User-Agent": "project-tracker-kb/1.0",
        "Accept": "text/html,image/*,*/*;q=0.5"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            ctype = (r.headers.get("Content-Type") or "") \
                .split(";")[0].strip().lower()
            if types and ctype not in types:
                raise ValueError("unsupported content type")
            data = r.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError("too large")
            return r.status, ctype, data, r.geturl()
    except urllib.error.HTTPError as e:
        return e.code, "", b"", url


class _Sanitizer(HTMLParser):
    def __init__(self, base_url, origin, fetch_image):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.origin = origin
        self.fetch_image = fetch_image
        self.out = []
        self.drop_depth = 0
        self.title = ""
        self._in_title = False

    def _same_origin(self, url):
        p = urlparse(url)
        return (p.scheme, p.hostname, p.port) == self.origin

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        if tag in _DROP_CONTENT:
            self.drop_depth += 1
            return
        if self.drop_depth or tag not in _TAGS:
            return
        keep = []
        for name, value in attrs:
            value = value or ""
            if tag == "a" and name == "href":
                target = urljoin(self.base_url, value)
                if value.startswith("#"):
                    keep.append(('href', value))
                elif self._same_origin(target):
                    p = urlparse(target)
                    rel = p.path + (("?" + p.query)
                                     if p.query else "")
                    keep.append(("href", "#kb"))
                    keep.append(("data-kb-path", rel))
                elif urlparse(target).scheme in ("http", "https"):
                    keep.append(("href", target))
                    keep.append(("data-kb-external", "1"))
                continue
            if tag == "img" and name == "src":
                target = urljoin(self.base_url, value)
                data_uri = ""
                if self._same_origin(target):
                    data_uri = self.fetch_image(target)
                if data_uri:
                    keep.append(("src", data_uri))
                elif urlparse(target).scheme == "https":
                    keep.append(("src", target))
                continue
            if name in _ATTRS:
                keep.append((name, value))
        attr_text = "".join(
            ' %s="%s"' % (n, _html.escape(v, quote=True))
            for n, v in keep)
        self.out.append("<%s%s>" % (tag, attr_text))

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in _DROP_CONTENT:
            if self.drop_depth:
                self.drop_depth -= 1
            return
        if self.drop_depth or tag not in _TAGS:
            return
        if tag not in ("br", "hr", "img"):
            self.out.append("</%s>" % tag)

    def handle_data(self, data):
        if self._in_title:
            self.title += data
            return
        if not self.drop_depth:
            self.out.append(_html.escape(data))


def kb_page(circle, path):
    """Sanitized fragment for one KB page. path is relative
    to the configured origin (empty = the configured URL)."""
    base = _kb_base(circle)
    if base is None:
        return 404, {"error": "knowledge base not set"}
    if not _host_public(base.hostname):
        return 403, {"error": "knowledge base host refused"}
    origin = (base.scheme, base.hostname, base.port)
    start = base.geturl()
    if path:
        if not path.startswith("/") or path.startswith("//"):
            return 400, {"error": "bad path"}
        start = "%s://%s%s%s" % (
            base.scheme, base.netloc, path, "")
    try:
        status, _ctype, data, final = _fetch(
            start, KB_MAX_BYTES,
            {"text/html", "application/xhtml+xml"})
    except ValueError as e:
        return 502, {"error": str(e)}
    except Exception:
        return 502, {"error": "knowledge base unreachable"}
    fp = urlparse(final)
    if (fp.scheme, fp.hostname, fp.port) != origin:
        return 502, {"error": "knowledge base redirected away"}
    if status != 200:
        return 502, {"error": "knowledge base returned %d"
                     % status,
                     "detail": "ログインが必要なページは、"
                     "この画面では表示できません。"}
    images = [0]

    def fetch_image(url):
        if images[0] >= KB_IMG_COUNT:
            return ""
        images[0] += 1
        try:
            st, ctype, blob, fin = _fetch(
                url, KB_IMG_MAX,
                {"image/png", "image/jpeg", "image/gif",
                 "image/webp"})
        except Exception:
            return ""
        fp2 = urlparse(fin)
        if st != 200 or (fp2.scheme, fp2.hostname,
                         fp2.port) != origin:
            return ""
        return "data:%s;base64,%s" % (
            ctype, base64.b64encode(blob).decode())

    parser = _Sanitizer(final, origin, fetch_image)
    parser.feed(data.decode("utf-8", "replace"))
    return 200, {"title": parser.title.strip()[:200],
                 "html": "".join(parser.out),
                 "url": final,
                 "path": fp.path + (("?" + fp.query)
                                     if fp.query else "")}


__all__ = ["kb_page"]
