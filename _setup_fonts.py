"""Скачивает и распаковывает три TTF-шрифта DejaVu Sans (с кириллицей)
в папку static/fonts. Запускается один раз при настройке проекта.
"""
import io
import os
import sys
import urllib.request
import zipfile

FONTS_DIR = os.path.join("static", "fonts")
WANTED = {
    "DejaVuSans.ttf": "dejavu-fonts-ttf-2.37/ttf/DejaVuSans.ttf",
    "DejaVuSans-Bold.ttf": "dejavu-fonts-ttf-2.37/ttf/DejaVuSans-Bold.ttf",
    "DejaVuSans-Oblique.ttf": "dejavu-fonts-ttf-2.37/ttf/DejaVuSans-Oblique.ttf",
}
URL = ("https://sourceforge.net/projects/dejavu/files/dejavu/"
       "2.37/dejavu-fonts-ttf-2.37.zip/download")


def main() -> int:
    os.makedirs(FONTS_DIR, exist_ok=True)

    print("Скачиваю архив DejaVu...", flush=True)
    data = urllib.request.urlopen(URL, timeout=60).read()
    print(f"Загружено {len(data)} байт.", flush=True)

    z = zipfile.ZipFile(io.BytesIO(data))
    have = set(z.namelist())

    for dst, src in WANTED.items():
        if src not in have:
            print(f"  В архиве нет {src}", file=sys.stderr)
            return 1
        out_path = os.path.join(FONTS_DIR, dst)
        with z.open(src) as src_f, open(out_path, "wb") as out_f:
            out_f.write(src_f.read())
        # Проверка сигнатуры TTF.
        with open(out_path, "rb") as check:
            sig = check.read(4)
        ok = sig == b"\x00\x01\x00\x00"
        print(f"  {dst}: {os.path.getsize(out_path)} байт, "
              f"сигнатура TTF {'OK' if ok else 'НЕВЕРНАЯ'}")
        if not ok:
            return 1

    print("Готово: шрифты установлены в", FONTS_DIR)
    return 0


if __name__ == "__main__":
    sys.exit(main())
