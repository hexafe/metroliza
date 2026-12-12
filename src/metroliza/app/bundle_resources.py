"""Portable ZIP names and the static resource graph of published Metroliza dashboards."""

import codecs
import hashlib
from html.parser import HTMLParser
from io import BufferedReader
from pathlib import Path, PureWindowsPath
import posixpath
import re
import unicodedata
from urllib.parse import unquote, urlsplit
from zipfile import BadZipFile, ZipFile


PLOTLY_NOTICE = "plotly.min.js.LICENSE.txt"
PLOTLY_SCRIPT = "plotly-2.27.0.min.js"
DASHBOARD_ASSETS = {".css", ".js", ".png", ".svg", ".webp", ".jpg", ".jpeg", ".woff2"}
OUTPUT_SUFFIXES = {".xlsx", ".html", ".htm"}
_UNSAFE = re.compile(r'[\x00-\x1f\x7f<>:"\\|?*\u202a-\u202e\u2066-\u2069]')
_CSS_URL = re.compile(r'''(?i)(?:url\(\s*["']?|@import\s+["'])([^)"']+)''')
_REMOTE = re.compile(rb'''(?i)(?:(?:https?|wss?|ftp)://|["'\x60]\s*//[^\s/"'\x60])''')
# An extra rejection check for obvious credential-bearing exports. Arbitrary labels,
# image contents and measurement values still need review by the sender.
_CREDENTIAL = re.compile(
    rb'''(?ix)
    \b(?:
        (?P<password>password|passwd|pwd)
        |(?P<token>(?:(?:api|access|refresh|oauth|id)[_-]?)?token)
        |(?P<secret>(?:client[_-]?)?secret)
        |(?P<api_key>api[_-]?key)
    )
    (?:\s*=|(?:["']|&quot;)\s*:) \s*(?:["']|&quot;)? [^\s"'<>;,&]
    |(?P<bearer_token>\bbearer\s+[a-z0-9._~+/-]+=*)
    |(?P<oauth_token>\bya29\.[\w-]+)
    |(?P<private_key>-----BEGIN[\x20A-Z]*PRIVATE\x20KEY-----)
    |(?P<connection_password>://[^/@\s]{1,128}:[^/@\s]{1,256}@)
    '''
)
_MISSING = "A dashboard resource is missing or is not local. Run the analysis again to package it."
_CHANGED = "A result or its resources changed after export. Run the analysis again to package it."
_BLOCK = 256 * 1024
_MAX_RESOURCE_METADATA_BYTES = 8_000_000


class BoundedZipReader(BufferedReader):
    """Bound the ZIP directory read while allowing streamed member reads."""

    def __init__(self, raw, limit):
        super().__init__(raw)
        self.limit = limit

    def read(self, size=-1):
        if size > self.limit:
            raise ValueError("ZIP metadata exceeds the size limit.")
        if size >= 0:
            return super().read(size)
        payload = super().read(self.limit + 1)
        if len(payload) > self.limit:
            raise ValueError("ZIP metadata exceeds the size limit.")
        return payload


def _portable_component(part):
    return (
        part and not part.endswith((".", " ")) and not _UNSAFE.search(part)
        and not PureWindowsPath(part).is_reserved()
        and len(part.encode("utf-8")) <= 255
    )


def validate_member_names(names):
    """Check every component, including aliases of directories and file/directory conflicts."""
    seen = {}
    for name in names:
        parts = name.split("/")
        if not all(_portable_component(part) for part in parts):
            raise ValueError("A results ZIP path is not portable. Choose a different output name.")
        parent = seen
        for index, part in enumerate(parts):
            key = unicodedata.normalize("NFC", part).casefold()
            directory = index < len(parts) - 1
            if key not in parent:
                parent[key] = (part, {} if directory else None)
            elif not directory or parent[key][0] != part or parent[key][1] is None:
                raise ValueError("Two results have conflicting names. Save them with different names.")
            parent = parent[key][1]


def _css_urls(text):
    return (match.group(1).strip() for match in _CSS_URL.finditer(text))


class _DashboardResources(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.urls = set()
        self.in_style = False
        self.features = set()

    def handle_starttag(self, tag, attrs):
        if tag == "base" or (tag == "meta" and str(dict(attrs).get("http-equiv")).lower() == "refresh"):
            raise ValueError(_MISSING)
        self.in_style = tag == "style"
        if tag == "img" and dict(attrs).get("src"):
            self.features.add("images")
        for key, value in attrs:
            if value:
                self._attribute(tag, key, value)

    def _attribute(self, tag, key, value):
        if key in {"href", "xlink:href", "src", "poster", "data-image-src", "background"} or (
            tag == "object" and key == "data"
        ):
            self.urls.add(value)
        elif key in {"srcset", "imagesrcset"}:
            self.urls.update(item.split()[0] for item in value.split(",") if item.strip())
        elif key == "style":
            self.urls.update(_css_urls(value))

    def handle_data(self, data):
        if self.in_style:
            self.urls.update(_css_urls(data))
        elif "randomly sampled points" in data:
            self.features.add("sampled")

    def handle_endtag(self, tag):
        if tag == "style":
            self.in_style = False


def _relative_asset(owner, reference):
    value = reference.strip()
    if value.startswith("#") or value.lower().startswith("data:image/"):
        return None
    url = urlsplit(value)
    path = unquote(url.path, errors="strict")
    if url.scheme or url.netloc or not path or path.startswith("/") or "\\" in path:
        raise ValueError(_MISSING)
    name = posixpath.normpath(posixpath.join(posixpath.dirname(owner), path))
    if name.startswith("../") or Path(name).suffix.lower() not in DASHBOARD_ASSETS:
        raise ValueError(_MISSING)
    return name


def check_for_credentials(data, name=None):
    match = _CREDENTIAL.search(data)
    if match:
        kind = match.lastgroup.replace("_", " ")
        # A suspicious filename can itself contain the value. Never echo it.
        location = name if name and not _CREDENTIAL.search(name.encode("utf-8")) else "a selected filename"
        raise ValueError(f"Possible {kind} in {location}. Remove it and export again.")


def _checked_blocks(stream, name, *, offline=False):
    tail = b""
    for block in iter(lambda: stream.read(_BLOCK), b""):
        window = tail + block
        check_for_credentials(window, name)
        if offline and _REMOTE.search(window):
            raise ValueError(_MISSING)
        tail = window[-512:]
        yield block


def _check_workbook(stream, name):
    # The outer file is compressed. Inspect the XML parts, including hidden sheets,
    # cell strings, embedded connections and relationship targets, without extracting.
    try:
        with ZipFile(stream) as book:
            for part in book.infolist():
                if part.filename.lower().endswith((".xml", ".rels")):
                    with book.open(part) as data:
                        for _ in _checked_blocks(data, name):
                            pass
    except BadZipFile as exc:
        raise ValueError("Could not inspect the workbook. Export it again.") from exc


def _is_bundled_runtime(path, expected):
    # Plotly contains inert documentation and mapping URLs. Only exempt our exact
    # local runtime, never an arbitrary script with the same filename.
    if path.name != PLOTLY_SCRIPT:
        return False
    runtime = Path(__file__).resolve().parents[1] / "resources" / "html_dashboard_assets" / PLOTLY_SCRIPT
    with runtime.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == expected


def _inspect_text(stream, name, suffix, digest, features):
    parser = _DashboardResources() if suffix in {".htm", ".html", ".svg"} else None
    decode = codecs.getincrementaldecoder("utf-8")()
    css = []
    for block in _checked_blocks(stream, name, offline=suffix in {".htm", ".html", ".css", ".js"}):
        digest.update(block)
        text = decode.decode(block)
        if "\x00" in text:
            raise ValueError("A selected text file is not portable UTF-8.")
        if parser:
            parser.feed(text)
        elif suffix == ".css":
            if stream.tell() > _MAX_RESOURCE_METADATA_BYTES:
                raise ValueError("Dashboard stylesheet exceeds the size limit.")
            css.append(text)
    decode.decode(b"", final=True)
    if parser:
        parser.close()
        features.update(parser.features)
    refs = parser.urls if parser else _css_urls("".join(css))
    return {asset for ref in refs if (asset := _relative_asset(name, ref))}


def inspect_file(path, name, expected):
    """Return the digest and dependencies for the exact bytes admitted to the plan."""
    suffix = path.suffix.lower()
    digest = hashlib.sha256()
    dependencies = set()
    features = set()
    with BoundedZipReader(path.open("rb", buffering=0), _MAX_RESOURCE_METADATA_BYTES) as stream:
        if _is_bundled_runtime(path, expected):
            digest = hashlib.file_digest(stream, "sha256")
        elif suffix in {".html", ".htm", ".svg", ".css", ".js", ".csv", ".txt"}:
            dependencies = _inspect_text(stream, name, suffix, digest, features)
        else:
            for block in _checked_blocks(stream, name):
                digest.update(block)
            if suffix == ".xlsx":
                stream.seek(0)
                if stream.read(2) == b"PK":
                    _check_workbook(stream, name)
    if expected is not None and digest.hexdigest() != expected:
        raise ValueError(_CHANGED)
    return digest.hexdigest(), dependencies, frozenset(features)
