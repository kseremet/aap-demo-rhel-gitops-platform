"""Read a published Quartz snapshot through one configured internal HTTP origin."""

import gzip
import io
import json
import re
import urllib.parse
import urllib.request
from functools import lru_cache


PAGE_ID = re.compile(r"(?:[\w.-]+/)*[\w.-]+", re.ASCII)
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
TERM = re.compile(r"[\w.-]+", re.ASCII)
MAX_CATALOG = 96 * 1024 * 1024
MAX_PAGE = 16 * 1024 * 1024
MAX_SECTION = 6500


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keep requests confined to the configured origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch(base_url, path, max_bytes):
    origin = urllib.parse.urlsplit(base_url)
    if (origin.scheme not in {"http", "https"} or not origin.hostname
            or origin.username is not None or origin.path not in {"", "/"}
            or origin.query or origin.fragment):
        raise ValueError("Invalid wiki service URL")
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with client.open(base_url.rstrip("/") + path, timeout=10) as response:
        data = response.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("Wiki response exceeds the configured size limit")
    return data


@lru_cache(maxsize=2)
def catalog(base_url):
    metadata = json.loads(fetch(base_url, "/reference/snapshot.json", 4096))
    snapshot = metadata["snapshot"]
    if not isinstance(snapshot, str) or not re.fullmatch(r"[0-9a-f]{20}", snapshot):
        raise ValueError("Invalid wiki snapshot identifier")
    data = fetch(base_url, f"/reference/{snapshot}/catalog.json.gz", MAX_CATALOG)
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
        index = stream.read(MAX_CATALOG + 1)
    if len(index) > MAX_CATALOG:
        raise ValueError("Wiki catalog exceeds the configured size limit")
    return snapshot, json.loads(index)


def search(base_url, query, kind=""):
    """Return a few excerpts with stable identifiers and browser links."""
    kind = kind.strip().casefold()
    if kind and kind not in {"role", "module"}:
        return {"error": "Use role or module as the documentation kind"}
    if kind:
        query = query.strip().casefold()
        if not re.fullmatch(r"(?:[a-z0-9_]+\.){0,2}[a-z0-9_]+", query):
            return {"error": "For kind searches, supply a bare component name or namespace.collection.component"}
        collection, _, name = query.rpartition(".")
        if collection and "." not in collection:
            return {"error": "Use the complete namespace.collection.component name"}
        snapshot, pages = catalog(base_url)
        section = f"{kind}: {name}"
        if kind == "role":
            readmes = []
            for page_id, page in pages.items():
                parts = page_id.split("/")
                if (len(parts) != 4 or parts[0] != "roles" or parts[3] != name
                        or (collection and parts[1] != collection)):
                    continue
                readmes.append({
                    "page_id": page_id, "title": page.get("title") or page_id, "section": "",
                    "version": parts[2], "reference_type": "role README",
                    "excerpt": (page.get("content") or "")[:340].strip(),
                    "url": base_url.rstrip("/") + "/" + urllib.parse.quote(page_id),
                })
            if readmes:
                return {"snapshot": snapshot, "matches": readmes[:5]}
        matches = []
        for page_id, page in pages.items():
            if not page_id.startswith("collections/") or (collection and page_id != f"collections/{collection}"):
                continue
            body = page.get("content") or ""
            # Quartz flattens heading markers on smaller pages. Large collection
            # pages keep their original Markdown in the same catalog.
            heading = section if kind == "role" else name
            pattern = rf"(?mi)^(?:### +)?{re.escape(heading)}[ \t]*$"
            # Module names live above the role entries in generated references.
            module_text = re.split(r"(?mi)^(?:## +)?roles(?: \(\d+\))?[ \t]*$", body, maxsplit=1)[0]
            match = re.search(pattern, body if kind == "role" else module_text)
            if match:
                matches.append({
                    "page_id": page_id, "title": page.get("title") or page_id,
                    "section": section, "excerpt": body[match.start():match.start() + 340].strip(),
                    "url": base_url.rstrip("/") + "/" + urllib.parse.quote(page_id),
                })
        return {"snapshot": snapshot, "matches": matches[:5]}

    terms = list(dict.fromkeys(TERM.findall(query[:240].casefold())))[:8]
    if not terms:
        return {"error": "Supply a role, variable, or documentation topic to search"}

    snapshot, pages = catalog(base_url)
    matches = []
    for page_id, page in pages.items():
        title = page.get("title") or page_id
        body = page.get("content") or ""
        heading = f"{page_id} {title}".casefold()
        text = body.casefold()
        offsets = [text.find(term) for term in terms]
        score = sum((8 if "_" in term or "." in term else 1)
                    * (5 if term in heading else int(position >= 0))
                    for term, position in zip(terms, offsets))
        if score:
            rare_term = next((position for term, position in zip(terms, offsets)
                              if "_" in term and position >= 0), None)
            position = rare_term if rare_term is not None else min(
                (position for position in offsets if position >= 0), default=0)
            start = max(0, position - 95)
            matches.append((score, page_id, title, body[start:start + 340].strip()))

    matches.sort(key=lambda item: (-item[0], item[1]))
    return {
        "snapshot": snapshot,
        "matches": [
            {"page_id": page_id, "title": title, "excerpt": excerpt,
             "url": base_url.rstrip("/") + "/" + urllib.parse.quote(page_id)}
            for _, page_id, title, excerpt in matches[:5]
        ],
    }


def read(base_url, page_id, section=""):
    """Return a bounded section of source Markdown and the matching Quartz URL."""
    if not PAGE_ID.fullmatch(page_id) or {".", ".."}.intersection(page_id.split("/")):
        return {"error": "Use a valid page_id from search_wiki"}
    snapshot, pages = catalog(base_url)
    if page_id not in pages:
        return {"error": "The page_id was not found in this snapshot"}

    path = urllib.parse.quote(page_id)
    markdown = fetch(base_url, f"/reference/{snapshot}/pages/{path}.md", MAX_PAGE).decode("utf-8")
    lines = markdown.splitlines(keepends=True)
    headings = [(number, match[1], match[2]) for number, line in enumerate(lines)
                if (match := HEADING.match(line))]
    result = {
        "page_id": page_id, "snapshot": snapshot, "url": f"{base_url.rstrip('/')}/{path}",
        "source_header": "".join(lines[:14])[:1200],
    }
    text = markdown
    if section.strip():
        query = section.strip().casefold()
        collection = page_id.startswith("collections/")
        module_name = query.removeprefix("module: ").strip()
        explicit_module = collection and module_name != query
        module_heading = None
        if collection:
            in_modules = False
            for item in headings:
                _, level, title = item
                if len(level) <= 2:
                    in_modules = len(level) == 2 and bool(re.fullmatch(r"modules(?: \(\d+\))?", title.casefold()))
                if in_modules and len(level) == 3 and title.casefold() == module_name:
                    module_heading = item
                    break
        role_heading = next((item for item in headings if item[2].casefold() == f"role: {query}"), None)
        if module_heading and role_heading and not explicit_module:
            return {**result, "error": "Name matches a role and a module. Specify the documentation kind.",
                    "sections": [f"role: {query}", f"module: {query}"]}
        heading = module_heading if explicit_module else next(
            (item for item in headings if item[2].casefold() == query), role_heading,
        )
        if heading is None and not (explicit_module or query.startswith("role: ")):
            heading = next((item for item in headings if query in item[2].casefold()), None)
        if heading is None and page_id.startswith("roles/") and re.fullmatch(r"[a-z0-9]+(?:_[a-z0-9]+)+", query):
            # Some upstream READMEs list variables within a shared section.
            token = re.compile(rf"(?<!\w){re.escape(query)}(?!\w)", re.IGNORECASE)
            number = next((i for i, line in enumerate(lines) if token.search(line)), None)
            if number is not None:
                end = next((i for i, _, _ in headings if i > number), len(lines))
                return {**result, "matched_variable": query,
                        "markdown": "".join(lines[number:end])[:MAX_SECTION],
                        "truncated": sum(map(len, lines[number:end])) > MAX_SECTION}
        if heading is None:
            return {**result, "error": "Section not found",
                    "sections": [title for _, _, title in headings[:180]]}
        start, level, title = heading
        end = next((number for number, depth, _ in headings
                    if number > start and len(depth) <= len(level)), len(lines))
        text = "".join(lines[start:end])
        result["section"] = f"module: {title}" if explicit_module else title
    elif len(text) > MAX_SECTION:
        result["sections"] = [title for _, _, title in headings[:180]]
    return {**result, "markdown": text[:MAX_SECTION], "truncated": len(text) > MAX_SECTION}


def tool_result(operation, *args):
    """Surface an unavailable wiki as a tool result without interrupting diagnosis."""
    try:
        result = operation(*args)
    except (OSError, ValueError, KeyError, AttributeError, TypeError) as error:
        result = {"error": f"Wiki lookup unavailable ({type(error).__name__})"}
    return json.dumps(result, ensure_ascii=False)
