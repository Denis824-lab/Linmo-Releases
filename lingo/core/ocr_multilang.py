"""Мультиязычный OCR: запускает Tesseract с разными языками и выбирает лучший."""

from __future__ import annotations

import os
import shutil

from PIL import Image, ImageOps


def _get_pytesseract():
    try:
        import pytesseract  # type: ignore
        return pytesseract
    except Exception:
        return None


USER_TESSDATA = os.path.join(
    os.environ.get("LOCALAPPDATA", ""), "TranslatorApp", "tessdata"
)


def _configure_tesseract():
    pytesseract = _get_pytesseract()
    if pytesseract is None:
        return None
    cmd = shutil.which("tesseract")
    if not cmd:
        for p in [
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        ]:
            if os.path.exists(p):
                cmd = p
                break
    if cmd:
        pytesseract.pytesseract.tesseract_cmd = cmd
    os.environ["TESSDATA_PREFIX"] = USER_TESSDATA
    return cmd


def _ocr_with_lang(image: Image.Image, lang: str) -> list[dict]:
    """Запустить Tesseract с указанным языком."""
    pytesseract = _get_pytesseract()
    if pytesseract is None:
        return []
    data = pytesseract.image_to_data(
        image, lang=lang, output_type=pytesseract.Output.DICT, config="--psm 3"
    )
    results = []
    for i in range(len(data["text"])):
        text = data["text"][i].strip()
        conf = int(data["conf"][i])
        if text and conf > 20:
            results.append({
                "text": text,
                "conf": conf,
                "x": data["left"][i],
                "y": data["top"][i],
                "w": data["width"][i],
                "h": data["height"][i],
                "block": data["block_num"][i],
                "par": data["par_num"][i],
                "line": data["line_num"][i],
            })
    return results


def ocr_multilang(image: Image.Image) -> list[dict]:
    """OCR с автовыбором языка: eng и rus, выбрать лучший."""
    if _configure_tesseract() is None:
        return []

    inverted = ImageOps.invert(image) if _is_dark(image) else image

    eng = _ocr_with_lang(inverted, "eng")
    rus = _ocr_with_lang(inverted, "rus")

    eng_score = sum(r["conf"] for r in eng)
    rus_score = sum(r["conf"] for r in rus)

    return eng if eng_score >= rus_score else rus


def _is_dark(image: Image.Image) -> bool:
    corners = []
    for pos in [(0, 0), (image.width - 1, 0),
                (0, image.height - 1), (image.width - 1, image.height - 1)]:
        if 0 <= pos[0] < image.width and 0 <= pos[1] < image.height:
            corners.append(image.getpixel(pos)[:3])
    if not corners:
        return True
    avg = sum(sum(c) / 3 for c in corners) / len(corners)
    return avg < 128
