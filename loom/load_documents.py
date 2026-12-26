"""Puts the Markdown files of a folder into Loom, one document for each file.

python /load_documents.py <folder> <ontology>
"""

import json
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

from loom.cli import main


def documents(folder: Path) -> Iterator[dict[str, str]]:
    for path in sorted(folder.rglob("*.md")):
        name = path.relative_to(folder)
        # Such as .git, or .obsidian.
        if any(part.startswith(".") for part in name.parts) or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as error:
            print(f"left out {name}: {type(error).__name__}")
            continue
        titles = (line[2:].strip() for line in text.splitlines() if line.startswith("# "))
        yield {"documentId": name.as_posix(), "name": next(titles, "") or path.stem, "body": text}


if __name__ == "__main__":
    folder, ontology = Path(sys.argv[1]), sys.argv[2]
    rows = list(documents(folder))
    if not rows:
        sys.exit("There are no readable .md files in the folder with the documents.")
    if problem := main(["apply", ontology, "--yes"]):
        sys.exit(problem)
    with tempfile.NamedTemporaryFile("w", suffix=".ndjson") as file:
        file.writelines(json.dumps(row) + "\n" for row in rows)
        file.flush()
        problem = main(["ingest", "documents", file.name, ontology, "--yes"])
    print(f"{len(rows)} documents")
    sys.exit(problem)
