"""Plain text of a resume (.pdf via pypdf, .docx via its XML), for answering
form questions. Read on demand; nothing is cached on disk."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

from pypdf import PdfReader


class ResumeError(Exception):
    pass


def resume_text(path: Path) -> str:
    try:
        if path.suffix.lower() == ".pdf":
            reader = PdfReader(str(path))
            text = "\n".join((page.extract_text() or "") for page in reader.pages)
        elif path.suffix.lower() == ".docx":
            with zipfile.ZipFile(path) as z:
                xml = z.read("word/document.xml").decode("utf-8", "replace")
            xml = re.sub(r"</w:p>", "\n", xml)
            xml = re.sub(r"<w:tab/>", "\t", xml)
            text = re.sub(r"<[^>]+>", "", xml)
            text = (text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
                        .replace("&quot;", '"').replace("&apos;", "'"))
        else:
            raise ResumeError("Resume must be .pdf or .docx")
    except ResumeError:
        raise
    except Exception as e:  # corrupt / encrypted files
        raise ResumeError(f"Couldn't read the resume text: {type(e).__name__}") from None
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    if not text:
        raise ResumeError("The resume has no extractable text (is it a scanned image?)")
    return text
