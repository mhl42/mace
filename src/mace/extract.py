"""Bounded converter subprocess: no network, no writes outside its work directory,
and no reads from the owner's home or the service data directory."""

import asyncio
import csv
import ctypes
import ctypes.util
import io
import json
import os
import posixpath
import pwd
import resource
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from .errors import MaceError
from .limits import CONVERTER_ENV, EXTRACT_SECONDS, PDF_PAGES
from .util import dumps
from .zipsafe import read_entry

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
MAX_RENDER_PIXELS = 40_000_000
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


# Directories that converters must not read. The service adds its data directory.
PRIVATE_PATHS = set()
PRIVATE_ENV = "MACE_CONVERTER_PRIVATE"


def private_paths(extra=()):
    home = pwd.getpwuid(os.getuid()).pw_dir
    return sorted({os.path.realpath(p) for p in [home, *PRIVATE_PATHS, *extra] if p})


def runtime_paths(private):
    """Read-only locations a converter needs even when they are inside a private directory."""
    paths = {
        sys.prefix,
        sys.exec_prefix,
        sys.base_prefix,
        sys.base_exec_prefix,
        str(Path(os.path.realpath(sys.executable)).parent),
        str(Path(__file__).resolve().parents[1]),
    }
    tesseract = shutil.which("tesseract")
    if tesseract:
        # The prefix holds libraries and language data. It is dropped below when it also
        # holds private data, so the directory of the program itself is listed separately.
        program = Path(os.path.realpath(tesseract))
        paths.update({str(program.parent), str(program.parent.parent)})
    resolved = {os.path.realpath(p) for p in paths}
    # Never re-open a complete private directory because a tool is installed at its top level.
    return sorted(p for p in resolved if not any(Path(q).is_relative_to(p) for q in private))


def landlock(work, private):
    """Confine filesystem access with Landlock. Returns False when the kernel has no support."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long

    def call(number, *args):
        return libc.syscall(ctypes.c_long(number), *args)

    # landlock_create_ruleset(NULL, 0, LANDLOCK_CREATE_RULESET_VERSION)
    abi = call(444, ctypes.c_void_p(None), ctypes.c_size_t(0), ctypes.c_uint32(1))
    if abi < 1:
        return False
    execute, write_file, read_file, read_dir = 1 << 0, 1 << 1, 1 << 2, 1 << 3
    read = execute | read_file | read_dir
    # remove_dir, remove_file, make_char, make_dir, make_reg, make_sock, make_fifo, make_block, make_sym
    write = write_file | sum(1 << bit for bit in range(4, 13))
    file_rights = execute | write_file | read_file
    if abi >= 2:
        write |= 1 << 13  # refer
    if abi >= 3:
        write |= 1 << 14  # truncate
        file_rights |= 1 << 14
    handled = ctypes.c_uint64(read | write)
    ruleset = call(444, ctypes.byref(handled), ctypes.c_size_t(8), ctypes.c_uint32(0))
    if ruleset < 0:
        raise MaceError("EXTRACTION_UNAVAILABLE", "Could not create the converter filesystem policy.")

    class PathBeneath(ctypes.Structure):
        _pack_ = 1
        _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]

    def allow(path, access, required=False):
        try:
            fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
        except OSError:
            if required:
                raise MaceError(
                    "EXTRACTION_UNAVAILABLE", "Could not open the converter work directory."
                ) from None
            return
        try:
            if not stat.S_ISDIR(os.fstat(fd).st_mode):
                access &= file_rights
            rule = PathBeneath(access, fd)
            # landlock_add_rule(ruleset, LANDLOCK_RULE_PATH_BENEATH, &rule, 0)
            failed = call(445, ctypes.c_int(ruleset), ctypes.c_int(1), ctypes.byref(rule), ctypes.c_uint32(0))
            if failed and required:
                raise MaceError("EXTRACTION_UNAVAILABLE", "Could not configure converter isolation.")
        finally:
            os.close(fd)

    try:
        # Landlock has allow rules only. Allow system trees, and leave out every tree
        # that holds user data, secrets of other processes, or shared temporary files.
        hidden = {"proc", "tmp", "run", "dev", "home", "root", "mnt", "media"}
        hidden |= {Path(p).parts[1] for p in private if len(Path(p).parts) > 1}
        for name in os.listdir("/"):
            target = Path(os.path.realpath("/" + name))
            if name not in hidden and len(target.parts) > 1 and target.parts[1] not in hidden:
                allow(str(target), read)
        for path in runtime_paths(private):
            allow(path, read)
        allow("/dev", read_file | read_dir)
        allow("/dev/null", read_file | write_file)
        for path in ("/proc/self", "/proc/cpuinfo", "/proc/meminfo", "/proc/stat"):
            allow(path, read_file | read_dir)
        allow(str(work), read | write, required=True)
        # prctl(PR_SET_NO_NEW_PRIVS, 1); then landlock_restrict_self(ruleset, 0)
        if libc.prctl(38, 1, 0, 0, 0) != 0 or call(446, ctypes.c_int(ruleset), ctypes.c_uint32(0)) != 0:
            raise MaceError("EXTRACTION_UNAVAILABLE", "Kernel denied converter filesystem isolation.")
    finally:
        os.close(ruleset)
    return True


def sandbox_limits(work=None):
    """Apply resource and isolation limits in the converter process. Returns warnings."""
    resource.setrlimit(resource.RLIMIT_CPU, (max(1, EXTRACT_SECONDS - 20), max(1, EXTRACT_SECONDS - 20)))
    # Darwin does not provide Linux's enforceable virtual-address-space limit.
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (1536 * 1024**2, 1536 * 1024**2))
    resource.setrlimit(resource.RLIMIT_FSIZE, (8 * 1024**2, 8 * 1024**2))
    resource.setrlimit(resource.RLIMIT_NOFILE, (128, 128))
    if sys.platform == "darwin":
        # Applied before Python starts by converter_command; inherited by OCR.
        return []
    if sys.platform != "linux":
        raise MaceError("EXTRACTION_UNAVAILABLE", "Isolated converters require Linux or macOS.")
    warnings = []
    private = private_paths(filter(None, os.environ.get(PRIVATE_ENV, "").split(os.pathsep)))
    if work is not None and not landlock(work, private):
        warnings.append(
            "This kernel has no Landlock support. The converter ran without filesystem confinement."
        )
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
        for name in (
            b"socket",
            b"connect",
            b"bind",
            b"listen",
            b"sendto",
            b"sendmsg",
            b"socketcall",
            # io_uring can open and connect sockets without the system calls above.
            b"io_uring_setup",
            b"io_uring_enter",
            b"io_uring_register",
            # No access to the memory or descriptors of other processes of this user.
            b"ptrace",
            b"process_vm_readv",
            b"process_vm_writev",
            b"pidfd_getfd",
        ):
            nr = lib.seccomp_syscall_resolve_name(name)
            if nr >= 0 and lib.seccomp_rule_add(ctx, 0x00050001, nr, 0) != 0:
                raise MaceError("EXTRACTION_UNAVAILABLE", "Could not configure converter isolation.")
        if lib.seccomp_load(ctx) != 0:
            raise MaceError("EXTRACTION_UNAVAILABLE", "Kernel denied converter isolation.")
    finally:
        lib.seccomp_release(ctx)
    return warnings


def seatbelt(work):
    """Seatbelt profile and parameters. Later rules take precedence over earlier ones."""
    private = sorted({*private_paths(), "/Users", "/Volumes"})
    readable = [*runtime_paths(private_paths()), os.path.realpath(work)]
    params = {"WORK": os.path.realpath(work)}
    params.update({f"PRIVATE{i}": path for i, path in enumerate(private)})
    params.update({f"READ{i}": path for i, path in enumerate(readable)})

    def subpaths(prefix, count):
        return " ".join(f'(subpath (param "{prefix}{i}"))' for i in range(count))

    profile = "".join(
        [
            "(version 1)(allow default)(deny network*)",
            "(deny file-write*)",
            '(allow file-write* (subpath (param "WORK")) (literal "/dev/null") (literal "/dev/dtracehelper"))',
            f"(deny file-read* {subpaths('PRIVATE', len(private))})",
            # Path resolution needs metadata of ancestors. Contents and listings stay denied.
            f"(allow file-read-metadata {subpaths('PRIVATE', len(private))})",
            f"(allow file-read* {subpaths('READ', len(readable))})",
        ]
    )
    return profile, params


def converter_command(command, work):
    if sys.platform == "darwin":
        sandbox = "/usr/bin/sandbox-exec"
        if not os.access(sandbox, os.X_OK):
            raise MaceError(
                "EXTRACTION_UNAVAILABLE",
                "macOS document extraction requires /usr/bin/sandbox-exec. Converter isolation is unavailable.",
            )
        profile, params = seatbelt(work)
        defines = [item for key, value in params.items() for item in ("-D", f"{key}={value}")]
        return [sandbox, *defines, "-p", profile, *command]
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
        # The document libraries read members without a bound. Prove first that every
        # stream inflates to exactly its declared size.
        for info in z.infolist():
            if not info.is_dir():
                read_entry(data, info, keep=False)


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
                # Page geometry is untrusted. Keep the bitmap inside the image pixel budget.
                width, height = rendered[i].get_size()
                scale = min(2.0, (MAX_RENDER_PIXELS / max(1.0, width * height)) ** 0.5)
                bitmap = rendered[i].render(scale=scale)
                extracted = ocr(bitmap.to_pil(), warnings)
                warnings.append(f"Page {i + 1} used OCR; review recognition quality.")
            lines.append(f"# Page {i + 1}\n\n{extracted}")
            contents.append(extracted)
        text = "\n\n".join(lines)
        readable_text = "\n".join(contents)
    elif suffix in (".png", ".jpg", ".jpeg", ".tif", ".tiff"):
        from PIL import Image, ImageSequence

        Image.MAX_IMAGE_PIXELS = MAX_RENDER_PIXELS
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
            "PYTHONDONTWRITEBYTECODE": "1",
            PRIVATE_ENV: os.pathsep.join(sorted(str(p) for p in PRIVATE_PATHS)),
        }
        env.update({name: os.environ[name] for name in CONVERTER_ENV if name in os.environ})
        with output.open("wb") as out:
            proc = await asyncio.create_subprocess_exec(
                *converter_command([sys.executable, "-m", "mace.extract", str(source)], tmp),
                stdout=out,
                stderr=asyncio.subprocess.DEVNULL,
                env=env,
                cwd=tmp,  # The service's own directory can be private to the converter.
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
        source = Path(sys.argv[1])
        isolation_warnings = sandbox_limits(source.parent)
        result = convert(source.read_bytes(), source.suffix)
        result["warnings"] = isolation_warnings + result["warnings"]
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
