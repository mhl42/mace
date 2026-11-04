"""Bounded, network-denied converter subprocess. No external resources are fetched."""

import asyncio
import csv
import ctypes
import ctypes.util
import io
import json
import os
import posixpath
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from .errors import MaceError
from .limits import CONVERTER_ENV, EXTRACT_SECONDS, PDF_PAGES
from .util import dumps

SUPPORTED = {
    ".txt",
    ".md",
    ".html",
    ".htm",
    ".pdf",
    ".docx",
    ".pptx",
    ".xlsx",
    ".csv",
    ".json",
    ".xml",
    ".epub",
    ".png",
    ".jpg",
    ".jpeg",
    ".tif",
    ".tiff",
}
MIMES = {
    "text/plain": ".txt",
    "text/markdown": ".md",
    "text/html": ".html",
    "application/pdf": ".pdf",
    "application/json": ".json",
    "text/csv": ".csv",
    "application/xml": ".xml",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/tiff": ".tiff",
    "application/epub+zip": ".epub",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
}


def sandbox_limits():
    resource.setrlimit(resource.RLIMIT_CPU, (max(1, EXTRACT_SECONDS - 20), max(1, EXTRACT_SECONDS - 20)))
    # Darwin does not provide Linux's enforceable virtual-address-space limit.
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (1536 * 1024**2, 1536 * 1024**2))
    resource.setrlimit(resource.RLIMIT_FSIZE, (8 * 1024**2, 8 * 1024**2))
    resource.setrlimit(resource.RLIMIT_NOFILE, (128, 128))
    if sys.platform == "darwin":
        # Applied before Python starts by converter_command; inherited by OCR.
        return
    if sys.platform != "linux":
        raise MaceError("EXTRACTION_UNAVAILABLE", "Isolated converters require Linux or macOS.")
    # Kernel-enforced network denial inherited by OCR children; fail closed if unavailable.
    library = ctypes.util.find_library("seccomp")
    if not library:
        raise MaceError("EXTRACTION_UNAVAILABLE", "Install libseccomp2 to enable isolated converters.")
    lib = ctypes.CDLL(library)
    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    lib.seccomp_load.argtypes = [ctypes.c_void_p]
    lib.seccomp_release.argtypes = [ctypes.c_void_p]
    ctx = lib.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW
    if not ctx:
        raise MaceError("EXTRACTION_UNAVAILABLE", "Could not initialize converter network isolation.")
    try:
        for name in (b"socket", b"connect", b"bind", b"listen", b"sendto", b"sendmsg", b"socketcall"):
            nr = lib.seccomp_syscall_resolve_name(name)
            if nr >= 0 and lib.seccomp_rule_add(ctx, 0x00050001, nr, 0) != 0:
                raise MaceError("EXTRACTION_UNAVAILABLE", "Could not configure converter isolation.")
        if lib.seccomp_load(ctx) != 0:
            raise MaceError("EXTRACTION_UNAVAILABLE", "Kernel denied converter isolation.")
    finally:
        lib.seccomp_release(ctx)


def converter_command(command):
    if sys.platform == "darwin":
        sandbox = "/usr/bin/sandbox-exec"
        if not os.access(sandbox, os.X_OK):
            raise MaceError(
                "EXTRACTION_UNAVAILABLE",
                "macOS document extraction requires /usr/bin/sandbox-exec. Network isolation is unavailable.",
            )
        return [sandbox, "-p", "(version 1)(allow default)(deny network*)", *command]
    if sys.platform != "linux":
        raise MaceError("EXTRACTION_UNAVAILABLE", "Isolated converters require Linux or macOS.")
    return command


def html_text(data):
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(data, "html.parser")
    if soup.find("input", attrs={"type": "password"}):
        raise MaceError(
            "FETCH_FAILED", "This document contains a login form. Authenticated pages are unsupported."
        )
    for e in soup(["script", "style", "noscript", "iframe", "object", "svg"]):
        e.decompose()
    for heading in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"]):
        heading.replace_with(
            "\n" + "#" * int(heading.name[1]) + " " + heading.get_text(" ", strip=True) + "\n"
        )
    return soup.get_text("\n", strip=True)


def check_zip(data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if len(z.infolist()) > 10000 or sum(i.file_size for i in z.infolist()) > 200 * 1024**2:
            raise MaceError("LIMIT_EXCEEDED", "Document archive expansion exceeds limits.")
        if any(i.flag_bits & 1 for i in z.infolist()):
            raise MaceError("UNSUPPORTED_FORMAT", "Encrypted documents are unsupported.")


def ocr(image, warnings):
    if not shutil.which("tesseract"):
        raise MaceError(
            "EXTRACTION_UNAVAILABLE",
            "OCR requires Tesseract with English data. On macOS run 'brew install tesseract'; "
            "on Debian/Ubuntu install tesseract-ocr and tesseract-ocr-eng.",
        )
    # Pipe the image directly: writing another PNG can exceed the converter's
    # 8 MiB file limit and depends on macOS/Leptonica temporary-path handling.
    with io.BytesIO() as stream:
        try:
            image.save(stream, format="PNG")
        except OSError:
            raise MaceError(
                "EXTRACTION_FAILED",
                "OCR could not prepare this image. Export it as a standard RGB PNG or JPEG and try again.",
                stage="ocr",
                reason="image_encoding_failed",
            ) from None
        try:
            output = subprocess.run(
                ["tesseract", "stdin", "stdout", "-l", "eng", "tsv"],
                input=stream.getvalue(),
                capture_output=True,
                timeout=90,
                check=True,
            )
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or b"").lower()
            if any(
                marker in detail
                for marker in (
                    b"failed loading language",
                    b"couldn't load any languages",
                    b"error opening data file",
                )
            ):
                raise MaceError(
                    "EXTRACTION_UNAVAILABLE",
                    "Tesseract could not load its English OCR language data. Check 'tesseract --list-langs', reinstall Tesseract if needed, and restart MACE.",
                    stage="ocr",
                    reason="language_data_unavailable",
                ) from None
            raise MaceError(
                "EXTRACTION_FAILED",
                f"OCR failed: Tesseract exited with status {exc.returncode}. Check the Tesseract installation and try a clear PNG or JPEG.",
                stage="ocr",
                reason="engine_failed",
                exit_status=exc.returncode,
            ) from None
        except subprocess.TimeoutExpired:
            raise MaceError(
                "LIMIT_EXCEEDED",
                "OCR exceeded 90 seconds for a page. Try a smaller, clearer image.",
                stage="ocr",
                reason="timeout",
            ) from None
        except OSError:
            raise MaceError(
                "EXTRACTION_UNAVAILABLE",
                "Tesseract could not start. Check the OCR installation and the service PATH, then restart MACE.",
                stage="ocr",
                reason="engine_unavailable",
            ) from None
    try:
        reader = csv.DictReader(io.StringIO(output.stdout.decode()), delimiter="\t")
        if not reader.fieldnames or not {"conf", "text"}.issubset(reader.fieldnames):
            raise ValueError()
        rows = list(reader)
        words = [r for r in rows if r.get("text", "").strip()]
        if words and sum(float(r["conf"]) for r in words) / len(words) < 60:
            warnings.append("Low OCR confidence; inspect captured source before relying on it.")
        return " ".join(r["text"] for r in words)
    except (KeyError, TypeError, ValueError, AttributeError):
        raise MaceError(
            "EXTRACTION_FAILED",
            "Tesseract returned invalid OCR output. Check its installation and TSV configuration.",
            stage="ocr",
            reason="invalid_output",
        ) from None


def convert(data, suffix):
    warnings = []
    readable_text = None
    if suffix in (".docx", ".pptx", ".xlsx", ".epub"):
        check_zip(data)
    if suffix in (".txt", ".md", ".csv", ".json", ".xml"):
        text = data.decode("utf-8-sig")
        if suffix == ".json":
            text = "```json\n" + json.dumps(json.loads(text), ensure_ascii=False, indent=2) + "\n```"
        elif suffix == ".xml":
            from defusedxml import ElementTree

            ElementTree.fromstring(text)
            text = "```xml\n" + text + "\n```"
        elif suffix == ".csv":
            rows = list(csv.reader(io.StringIO(text)))
            text = "\n".join(" | ".join(cell.replace("|", "\\|") for cell in row) for row in rows)
    elif suffix in (".html", ".htm"):
        text = html_text(data)
    elif suffix == ".docx":
        from docx import Document

        doc = Document(io.BytesIO(data))
        lines = [p.text for p in doc.paragraphs]
        for table in doc.tables:
            lines.extend(" | ".join(c.text for c in row.cells) for row in table.rows)
        text = "\n\n".join(lines)
    elif suffix == ".pptx":
        from pptx import Presentation

        prs = Presentation(io.BytesIO(data))
        lines = []
        for i, slide in enumerate(prs.slides, 1):
            lines += [f"# Slide {i}"]
            for shape in slide.shapes:
                if shape.has_text_frame:
                    lines.append(shape.text)
                if shape.has_table:
                    lines.extend(" | ".join(c.text for c in r.cells) for r in shape.table.rows)
            if slide.has_notes_slide:
                lines.append("Notes: " + slide.notes_slide.notes_text_frame.text)
        text = "\n\n".join(lines)
    elif suffix == ".xlsx":
        from openpyxl import load_workbook

        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
        lines = []
        for sheet in workbook:
            if sheet.max_row and sheet.max_column and sheet.max_row * sheet.max_column > 1000000:
                raise MaceError("LIMIT_EXCEEDED", "Spreadsheet exceeds one million cells per sheet.")
            lines.append("# Sheet: " + sheet.title)
            lines.extend(
                " | ".join("" if c is None else str(c) for c in row)
                for row in sheet.iter_rows(values_only=True)
            )
        workbook.close()
        text = "\n".join(lines)
        warnings.append("Formulas are preserved as text and were not executed.")
    elif suffix == ".epub":
        from defusedxml import ElementTree as ET

        with zipfile.ZipFile(io.BytesIO(data)) as z:
            container = ET.fromstring(z.read("META-INF/container.xml"))
            opf = next(e.attrib["full-path"] for e in container.iter() if e.tag.endswith("rootfile"))
            package = ET.fromstring(z.read(opf))
            items = {e.attrib["id"]: e.attrib["href"] for e in package.iter() if e.tag.endswith("}item")}
            order = [e.attrib["idref"] for e in package.iter() if e.tag.endswith("}itemref")]
            text = "\n\n".join(
                html_text(z.read(posixpath.normpath(posixpath.join(posixpath.dirname(opf), items[i]))))
                for i in order
            )
    elif suffix == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise MaceError("UNSUPPORTED_FORMAT", "Encrypted PDFs are unsupported.")
        if len(reader.pages) > PDF_PAGES:
            raise MaceError("LIMIT_EXCEEDED", f"Split PDFs larger than {PDF_PAGES} pages before importing.")
        lines, contents, rendered = [], [], None
        for i, page in enumerate(reader.pages):
            extracted = page.extract_text() or ""
            if len(extracted.strip()) < 30:
                import pypdfium2

                if rendered is None:
                    rendered = pypdfium2.PdfDocument(data)
                bitmap = rendered[i].render(scale=2)
                extracted = ocr(bitmap.to_pil(), warnings)
                warnings.append(f"Page {i + 1} used OCR; review recognition quality.")
            lines.append(f"# Page {i + 1}\n\n{extracted}")
            contents.append(extracted)
        text = "\n\n".join(lines)
        readable_text = "\n".join(contents)
    elif suffix in (".png", ".jpg", ".jpeg", ".tif", ".tiff"):
        from PIL import Image, ImageSequence

        Image.MAX_IMAGE_PIXELS = 40_000_000
        with Image.open(io.BytesIO(data)) as img:
            if getattr(img, "n_frames", 1) > PDF_PAGES:
                raise MaceError("LIMIT_EXCEEDED", f"Image exceeds {PDF_PAGES} frames.")
            contents = [ocr(frame, warnings) for frame in ImageSequence.Iterator(img)]
            text = "\n\n".join(f"# Frame {i + 1}\n\n{part}" for i, part in enumerate(contents))
            readable_text = "\n".join(contents)
        warnings.append("OCR text; inspect recognition quality against the original.")
    else:
        raise MaceError(
            "UNSUPPORTED_FORMAT",
            "Unsupported file format. Use a documented text, Office, PDF, EPUB, or image format.",
        )
    if len((text if readable_text is None else readable_text).strip()) < 8:
        raise MaceError(
            "EXTRACTION_EMPTY", "No useful text was extracted. Check file readability or OCR quality."
        )
    return {"text": text, "warnings": list(dict.fromkeys(warnings)), "converter": "mace-native/0.1.0"}


async def extract(data, filename, mime="", confidential=False):
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED:
        suffix = MIMES.get(mime, suffix)
    if suffix not in SUPPORTED:
        raise MaceError("UNSUPPORTED_FORMAT", "Unsupported file format.")
    # Prefer memory-backed conversion for confidential documents on Linux. Other
    # hosts use a private temporary directory removed on success/failure/cancel.
    private_dir = (
        "/dev/shm" if confidential and sys.platform == "linux" and os.access("/dev/shm", os.W_OK) else None
    )
    with tempfile.TemporaryDirectory(prefix="mace-extract-", dir=private_dir) as tmp:
        source, output = Path(tmp) / ("input" + suffix), Path(tmp) / "output.json"
        source.write_bytes(data)
        # Never pass provider secrets or client credentials to document parsers.
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "LANG": "C.UTF-8",
            "HOME": tmp,
            "TMPDIR": tmp,
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        }
        env.update({name: os.environ[name] for name in CONVERTER_ENV if name in os.environ})
        with output.open("wb") as out:
            proc = await asyncio.create_subprocess_exec(
                *converter_command([sys.executable, "-m", "mace.extract", str(source)]),
                stdout=out,
                stderr=asyncio.subprocess.DEVNULL,
                env=env,
                start_new_session=True,
            )
            try:
                await asyncio.wait_for(proc.wait(), EXTRACT_SECONDS)
            except (TimeoutError, asyncio.CancelledError):
                os.killpg(proc.pid, signal.SIGKILL)
                await proc.wait()
                if asyncio.current_task().cancelling():
                    raise
                raise MaceError("LIMIT_EXCEEDED", f"Extraction exceeded {EXTRACT_SECONDS} seconds.") from None
        try:
            result = json.loads(output.read_text())
        except (ValueError, UnicodeError):
            raise MaceError(
                "EXTRACTION_FAILED", "Converter failed or exceeded its memory/output limit."
            ) from None
        if "error" in result:
            failure = dict(result["error"])
            raise MaceError(failure.pop("code"), failure.pop("message"), **failure)
        return result


if __name__ == "__main__":
    try:
        sandbox_limits()
        source = Path(sys.argv[1])
        result = convert(source.read_bytes(), source.suffix)
    except MaceError as exc:
        result = exc.result()
    except Exception as exc:
        result = {
            "error": {
                "code": "EXTRACTION_FAILED",
                "message": f"Document conversion failed ({type(exc).__name__}). Check the file format and installed converter dependencies.",
                "stage": "converter",
                "reason": type(exc).__name__,
            }
        }
    print(dumps(result))
