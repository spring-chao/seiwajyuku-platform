"""Bounded text extraction process. Does not render media, scripts or linked resources."""
import io
import json
import sys
import zipfile


def read_docx(data):
    from defusedxml.ElementTree import fromstring
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = archive.infolist()
        if len(members) > 800 or sum(m.file_size for m in members) > 32 * 1024 * 1024:
            raise ValueError()
        if any(m.filename.lower().endswith((".bin", ".exe", ".vba", ".dll")) for m in members):
            raise ValueError()
        archive.getinfo("[Content_Types].xml")
        xml = archive.read("word/document.xml")
        if len(xml) > 4 * 1024 * 1024:
            raise ValueError()
        root = fromstring(xml, forbid_dtd=True)
        ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        if root.tag != ns + "document":
            raise ValueError()
        for n, p in enumerate(root.iter(ns + "p"), 1):
            yield f"第{n}段", "".join(t.text or "" for t in p.iter(ns + "t"))


def read_pdf(data):
    from pypdf import PdfReader
    doc = PdfReader(io.BytesIO(data))
    if doc.is_encrypted:
        return
    for i, page in enumerate(doc.pages):
        if i >= 40:
            yield "", ""
            return
        for line in page.extract_text().splitlines():
            yield f"第{i+1}页", line


def read_text(data):
    for n, line in enumerate(data.decode("utf-8-sig").splitlines(), 1):
        if "\0" in line:
            raise ValueError()
        yield f"第{n}行", line


if __name__ == "__main__":
    try:
        if sys.platform.startswith("linux"):
            import resource
            resource.setrlimit(resource.RLIMIT_AS, (384 << 20, 384 << 20))
            resource.setrlimit(resource.RLIMIT_CPU, (6, 6))
        reader = {"pdf": read_pdf, "docx": read_docx, "txt": read_text, "md": read_text}[sys.argv[1]]
        rows, size, partial = [], 0, False
        for location, text in reader(sys.stdin.buffer.read()):
            text = " ".join(text.split())
            size += len(text)
            if not location or size > 60000 or len(rows) >= 1500:
                partial = True
                break
            if text:
                rows.append([location, text])
        print(json.dumps([rows, partial]))
    except Exception:
        sys.exit(2)
