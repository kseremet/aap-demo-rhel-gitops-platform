"""Build the internal Quartz site and a versioned copy of its reference data."""

import argparse
import gzip
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path


def stage_page(path, data):
    """Split unusually large generated reference pages at module headings."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Some generated collection descriptions include this invalid CSS declaration.
    # Quartz's JSX renderer requires valid inline CSS. Preserve the source bytes separately.
    data = data.replace(b'style="list-style-type,square"', b'style="list-style-type: square"')
    if len(data) <= 256 * 1024:
        path.write_bytes(data)
        return False

    markdown = data.decode("utf-8")
    sections = re.split(r"(?m)(?=^#{2,3} )", markdown)
    parts = []
    part, size = [], 0
    for section in sections[1:]:
        section_size = len(section.encode("utf-8"))
        if part and size + section_size > 256 * 1024:
            parts.append(part)
            part, size = [], 0
        part.append(section)
        size += section_size
    if part:
        parts.append(part)
    if not parts:
        path.write_bytes(data)
        return False

    title = markdown.splitlines()[0].removeprefix("# ")
    links = []
    for number, part in enumerate(parts, 1):
        destination = path.with_name(f"{path.stem}--part-{number:02}.md")
        heading = part[0].splitlines()[0].lstrip("# ")
        destination.write_text(
            f"# {title} · Part {number}\n\n[[{path.stem}|Collection overview]]\n\n"
            + "".join(part), encoding="utf-8"
        )
        links.append(f"- [[{destination.stem}|Part {number} · {heading}]]")
    path.write_text(sections[0] + "\n## Reference sections\n\n" + "\n".join(links) + "\n",
                    encoding="utf-8")
    return True


def collection_readmes(source):
    """Publish complete role READMEs with provenance from the installed manifest."""
    info = json.loads((source / "MANIFEST.json").read_text())["collection_info"]
    name = f"{info['namespace']}.{info['name']}"
    version = info["version"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", name) or not re.fullmatch(r"\d+\.\d+\.\d+(?:[-.][\w.-]+)?", version):
        raise ValueError("Invalid role collection name or version")
    destination = Path("roles") / name / version
    pages = {}
    links = []
    for readme in sorted((source / "roles").glob("*/README.md")):
        role = readme.parent.name
        title = f"{name}.{role} · {version}"
        header = (f"---\ntitle: {json.dumps(title)}\n---\n\n"
                  f"**Collection**: `{name}` **Version**: `{version}`\n\n"
                  f"**Source**: Installed collection `roles/{role}/README.md`\n\n")
        pages[destination / f"{role}.md"] = header.encode() + readme.read_bytes()
        links.append(f"- [[{(destination / role).as_posix()}|{role}]]")
    if not pages:
        raise ValueError(f"No role READMEs in {name} {version}")
    return pages, f"# {name} role READMEs · {version}\n\n" + "\n".join(links) + "\n"


def build_snapshot(wiki, quartz, context, service_host, roles_collection=None):
    public = context / "public"
    content = context / "content"
    pages = {}
    for folder in ("wiki", "collections"):
        for source in sorted((wiki / folder).rglob("*.md")):
            if source.is_symlink() or not source.is_file():
                continue
            path = source.relative_to(wiki)
            if path == Path("wiki/index.md"):
                path = Path("index.md")
            pages[path] = source.read_bytes()

    if Path("index.md") not in pages or not any(p.parts[0] == "collections" for p in pages):
        raise ValueError("The wiki snapshot must contain wiki/index.md and collection pages")
    if roles_collection:
        role_pages, index = collection_readmes(roles_collection)
        pages.update(role_pages)
        pages[Path("role-readmes.md")] = index.encode()
        pages[Path("index.md")] += b"\n\n[[role-readmes|Versioned collection role READMEs]]\n"

    # Stage only rendered wiki and collection sources. Custom imports and ingest state
    # stay in the authoring checkout. Keep the Markdown bytes for exact YAML examples.
    digest = hashlib.sha256()
    split_pages = set()
    for path, data in pages.items():
        digest.update(path.as_posix().encode() + b"\0" + hashlib.sha256(data).digest())
        if stage_page(content / path, data):
            split_pages.add(path)
    snapshot = digest.hexdigest()[:20]

    config = quartz / "quartz.config.ts"
    settings = {
        'baseUrl: "quartz.jzhao.xyz"': f"baseUrl: {json.dumps(service_host)}",
        'pageTitle: "Quartz 4"': 'pageTitle: "AAP knowledge wiki"',
        'analytics: {\n      provider: "plausible",\n    }': "analytics: null",
        'fontOrigin: "googleFonts"': 'fontOrigin: "local"',
        'priority: ["frontmatter", "git", "filesystem"]': 'priority: ["frontmatter", "filesystem"]',
        "Plugin.CustomOgImages(),": "",
    }
    original = config.read_text()
    for before, after in settings.items():
        if before not in original:
            raise ValueError(f"Pinned Quartz configuration missing {before}")
        original = original.replace(before, after, 1)
    config.write_text(original)
    subprocess.run(
        ["node", "quartz/bootstrap-cli.mjs", "build",
         "--directory", str(content), "--output", str(public)],
        cwd=quartz, check=True,
    )

    # Verify that the URL-to-Markdown mapping agrees with the pinned Quartz
    # build before publishing a snapshot. The site also uses its own JSON for search.
    index = json.loads((public / "static/contentIndex.json").read_bytes())
    catalog = {}
    reference = public / "reference" / snapshot
    for path, data in pages.items():
        page_id = path.with_suffix("").as_posix()
        if page_id not in index:
            raise ValueError(f"Quartz did not index {page_id}")
        catalog[page_id] = {
            "title": index[page_id]["title"],
            "content": data.decode("utf-8") if path in split_pages else index[page_id]["content"],
        }
        destination = reference / "pages" / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)

    with (reference / "catalog.json.gz").open("wb") as stream:
        with gzip.GzipFile(fileobj=stream, mode="wb", mtime=0) as compressed:
            compressed.write(json.dumps(catalog, ensure_ascii=False, separators=(",", ":")).encode())
    (reference.parent / "snapshot.json").write_text(json.dumps({"snapshot": snapshot}))

    # Keep the OpenShift binary build context limited to the serving image inputs.
    shutil.rmtree(content)
    for name in ("Containerfile", "nginx.conf"):
        shutil.copyfile(Path(__file__).with_name(name), context / name)
    print(f"Quartz snapshot {snapshot} contains {len(pages)} Markdown pages", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("wiki", "quartz", "context"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--service-host", required=True)
    parser.add_argument("--roles-collection", type=Path)
    build_snapshot(**vars(parser.parse_args()))
