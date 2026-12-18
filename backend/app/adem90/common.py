import hashlib
import re
from pathlib import Path

_SHA_BLOCK = 1 << 20


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(_SHA_BLOCK), b""):
            digest.update(block)
    return digest.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def slug(text: str) -> str:
    """ASCII-имя для файла выгрузки: разделители и прочие символы → «_»."""
    return re.sub(r"[^A-Za-z0-9.]+", "_", text).strip("_")
