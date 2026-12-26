"""Bounded text extraction process. Does not render media, scripts or linked resources."""
import io
import json
import re
import sys
import zipfile


def read_office(data, slides=False):
    from defusedxml.ElementTree import fromstring
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = archive.infolist()
        if len(members) > 800 or sum(m.file_size for m in members) > 32 * 1024 * 1024:
            raise ValueError()
        if any(m.filename.lower().endswith((".bin", ".exe", ".vba", ".dll")) or
               "/embeddings/" in m.filename.lower() for m in members):
            raise ValueError()
        archive.getinfo("[Content_Types].xml")
        if slides:
            archive.getinfo("ppt/presentation.xml")
            files = sorted((int(match[1]), name) for name in archive.namelist()
                           if (match := re.fullmatch(r"ppt/slides/slide(\d+)\.xml", name)))
            if not files:
                raise ValueError()
            ns = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
            for index, name in files:
                root = fromstring(archive.read(name), forbid_dtd=True)
                if root.tag != "{http://schemas.openxmlformats.org/presentationml/2006/main}sld":
                    raise ValueError()
                for p in root.iter(ns + "p"):
                    yield f"幻灯片{index}", "".join(t.text or "" for t in p.iter(ns + "t"))
            return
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
        yield "", ""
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
        reader = {"pdf": read_pdf, "docx": read_office, "pptx": lambda data: read_office(data, True),
                  "txt": read_text, "md": read_text}[sys.argv[1]]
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
