"""
Превращает нарисованную картинку icon.png в правильную иконку icon.ico.

Как пользоваться:
  1. Нарисуйте иконку и сохраните её как icon.png в этой папке
     (лучше всего квадрат 256x256 или 512x512, с прозрачным фоном).
  2. Дважды кликните по «Сделать иконку.bat» (или запустите этот файл).

Готовый icon.ico будет содержать все нужные размеры, чтобы иконка выглядела
чётко и в маленьком, и в большом виде.
"""

import os
import sys

from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(HERE, "assets")
SRC = os.path.join(ASSETS, "icon.png")
DST = os.path.join(ASSETS, "icon.ico")

SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]


def main() -> None:
    if not os.path.exists(SRC):
        print("Не найден файл icon.png рядом с этим скриптом.")
        print("Нарисуйте иконку, сохраните как icon.png (квадрат, лучше 256x256) и повторите.")
        input("Нажмите Enter…")
        sys.exit(1)

    image = Image.open(SRC).convert("RGBA")
    # делаем квадрат, если картинка не квадратная (вписываем по центру)
    if image.width != image.height:
        side = max(image.width, image.height)
        square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        square.paste(image, ((side - image.width) // 2, (side - image.height) // 2))
        image = square

    image.save(DST, format="ICO", sizes=SIZES)
    print(f"Готово! Иконка сохранена: {DST}")
    input("Нажмите Enter…")


if __name__ == "__main__":
    main()
