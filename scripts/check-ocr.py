"""Exercise the actual isolated PNG/PDF OCR path using generated, nonprivate data."""

import asyncio
import io
import platform
import shutil
import sys

from PIL import Image, ImageDraw, ImageFont

from mace.errors import MaceError
from mace.extract import extract


async def main():
    print(f"System: {platform.system()} {platform.machine()}; Python {platform.python_version()}")
    print("Tesseract on PATH:", "found" if shutil.which("tesseract") else "not found")
    print("Testing generated samples only; no vault, private files, or model calls are used.")
    image = Image.new("RGB", (1600, 500), "white")
    ImageDraw.Draw(image).text(
        (50, 100), "MACE OCR CHECK 123456", font=ImageFont.load_default(size=48), fill="black"
    )
    failures = 0
    for suffix, format in [("png", "PNG"), ("pdf", "PDF")]:
        with io.BytesIO() as data:
            image.save(data, format=format)
            try:
                result = await extract(data.getvalue(), "ocr-check." + suffix, confidential=True)
                if "123456" not in result["text"]:
                    failures += 1
                    print(f"{format}: FAIL — OCR did not recognize the synthetic test number.")
                else:
                    print(f"{format}: PASS — isolated OCR recognized the synthetic test number.")
            except MaceError as exc:
                failures += 1
                stage = exc.details.get("stage", "converter")
                print(f"{format}: FAIL — {exc.code} ({stage}): {exc.message}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
