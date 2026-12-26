"""ingest.py — 多格式 → Markdown 统一摄入.

支持 .md/.txt 原样、.pdf（pypdf）、.docx（python-docx）、.html（BeautifulSoup 取正文）。
统一转 Markdown，规范化后计算 content sha256；同名同 sha 的文档重复 ingest 幂等
（返回相同 doc_id 与相同文本，chunk 集一致）。

doc_id 规则（确定性、无碰撞）：
- docs/ 下的文件：去 docs/ 前缀，父目录以 `__` 连接，如 rag_corpus__01-script-structure
- 其他位置：repo__<stem>
- 同名 doc_id（sha 不同）时 ingest 返回 changed=True，由上层删除旧 chunks 后重建。
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

SUPPORTED_SUFFIXES = {".md", ".markdown", ".txt", ".pdf", ".docx", ".html", ".htm"}


@dataclass
class IngestedDoc:
    doc_id: str
    path: str
    title: str
    text_md: str
    sha256: str
    fmt: str
    n_chars: int


def normalize(text: str) -> str:
    """跨格式规范化：Unicode NFC、统一换行、压平 3+ 空行、去行尾空白。幂等的基石。"""
    text = unicodedata.normalize("NFC", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [ln.rstrip() for ln in text.split("\n")]
    out: list[str] = []
    blank = 0
    for ln in lines:
        if ln.strip():
            out.append(ln)
            blank = 0
        else:
            blank += 1
            if blank <= 1:
                out.append("")
    while out and not out[-1]:
        out.pop()
    return "\n".join(out) + "\n"


def sha256_text(text: str) -> str:
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()


def doc_id_for(path: Path, root: Path) -> str:
    rel = path.resolve().relative_to(root.resolve())
    parts = list(rel.with_suffix("").parts)
    stem = re.sub(r"[^0-9A-Za-z_\u4e00-\u9fff-]+", "-", parts[-1])
    if parts[0] == "docs" and len(parts) > 1:
        parts = parts[1:]
    elif len(parts) == 1:
        return f"repo__{stem}"
    return "__".join(parts[:-1] + [stem]) if len(parts) > 1 else stem


def _from_pdf(path: Path) -> str:
    from pypdf import PdfReader
    reader = PdfReader(str(path))
    pages = []
    for i, page in enumerate(reader.pages, 1):
        t = (page.extract_text() or "").strip()
        if t:
            pages.append(f"## Page {i}\n\n{t}\n")
    return "\n".join(pages) if pages else ""


def _from_docx(path: Path) -> str:
    import docx  # python-docx
    doc = docx.Document(str(path))
    out: list[str] = []
    for para in doc.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        style = (para.style.name or "").lower()
        if style.startswith("heading"):
            try:
                level = int(style.split()[-1])
            except ValueError:
                level = 2
            out.append("#" * min(level + 1, 6) + " " + text)
        else:
            out.append(text)
    for table in doc.tables:
        rows = ["| " + " | ".join(c.text.strip() for c in row.cells) + " |"
                for row in table.rows]
        if rows:
            out.append("\n".join(rows))
    return "\n\n".join(out)


def _from_html(path: Path) -> str:
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(path.read_bytes(), "lxml")
    for tag in soup(["script", "style", "nav", "footer", "header", "aside", "noscript"]):
        tag.decompose()
    node = soup.find("article") or soup.find("main") or soup.body or soup
    text = node.get_text("\n")
    return text


def read_any(path: Path) -> tuple[str, str]:
    """返回 (markdown 文本, fmt)。.md/.txt 原样；pdf/docx/html 提取正文。"""
    suffix = path.suffix.lower()
    if suffix in (".md", ".markdown", ".txt"):
        return path.read_text(encoding="utf-8", errors="replace"), suffix.lstrip(".")
    if suffix == ".pdf":
        return _from_pdf(path), "pdf"
    if suffix == ".docx":
        return _from_docx(path), "docx"
    if suffix in (".html", ".htm"):
        return _from_html(path), "html"
    raise ValueError(f"unsupported suffix: {suffix} ({path})")


def _title_of(text: str, path: Path) -> str:
    for ln in text.split("\n"):
        s = ln.strip()
        if s.startswith("#"):
            return s.lstrip("#").strip()
        if s:
            return s[:80]
    return path.stem


def ingest_file(path: Path, root: Path | None = None) -> IngestedDoc:
    path = Path(path)
    if path.suffix.lower() not in SUPPORTED_SUFFIXES:
        raise ValueError(f"unsupported file: {path}")
    root = root or Path.cwd()
    text, fmt = read_any(path)
    text = normalize(text)
    return IngestedDoc(
        doc_id=doc_id_for(path, root), path=str(path), title=_title_of(text, path),
        text_md=text, sha256=sha256_text(text), fmt=fmt, n_chars=len(text),
    )


def ingest_paths(paths, root: Path | None = None) -> list[IngestedDoc]:
    docs: list[IngestedDoc] = []
    for p in paths:
        p = Path(p)
        if p.is_dir():
            docs.extend(ingest_directory(p, root=root))
        elif p.is_file():
            docs.append(ingest_file(p, root=root))
    return docs


def ingest_directory(directory, root: Path | None = None,
                     skip_patterns: tuple[str, ...] = ("node_modules",)) -> list[IngestedDoc]:
    directory = Path(directory)
    root = root or Path.cwd()
    files = sorted(
        f for f in directory.rglob("*")
        if f.is_file() and f.suffix.lower() in SUPPORTED_SUFFIXES
        and not any(pat in str(f) for pat in skip_patterns)
    )
    return [ingest_file(f, root=root) for f in files]
