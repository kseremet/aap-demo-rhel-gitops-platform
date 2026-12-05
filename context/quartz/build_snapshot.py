"""Build the internal Quartz site and a versioned copy of its reference data."""

import argparse
import gzip
import hashlib
import json
import shutil
import subprocess
from pathlib import Path


def build_snapshot(wiki, quartz, context, service_host):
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

    # Stage only rendered wiki and collection sources. Custom imports and ingest state
    # stay in the authoring checkout. Keep the Markdown bytes for exact YAML examples.
    digest = hashlib.sha256()
    for path, data in pages.items():
        digest.update(path.as_posix().encode() + b"\0" + hashlib.sha256(data).digest())
        destination = content / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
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
    reference = public / "reference" / snapshot
    for path, data in pages.items():
        page_id = path.with_suffix("").as_posix()
        if page_id not in index:
            raise ValueError(f"Quartz did not index {page_id}")
        destination = reference / "pages" / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)

    with (reference / "catalog.json.gz").open("wb") as stream:
        with gzip.GzipFile(fileobj=stream, mode="wb", mtime=0) as compressed:
            compressed.write(json.dumps(index, ensure_ascii=False, separators=(",", ":")).encode())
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
    build_snapshot(**vars(parser.parse_args()))
