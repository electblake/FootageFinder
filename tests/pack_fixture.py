from io import BytesIO
import json
from zipfile import ZipFile

from PIL import Image, ImageDraw


def write_pack(path, name, color="orange"):
    sticker = Image.new("RGBA", (72, 72))
    draw = ImageDraw.Draw(sticker)
    draw.ellipse((2, 2, 69, 69), fill=color)
    draw.polygon([(12, 24), (38, 12), (55, 53)], fill="navy")
    draw.rectangle((24, 47, 39, 61), fill="white")
    png = BytesIO()
    sticker.save(png, format="PNG")
    images = []
    with ZipFile(path, "w") as archive:
        for key, title in (("1f602", "face with tears of joy"), ("abcd", "circle")):
            file = f"images/{title} -- {key}.png"
            archive.writestr(file, png.getvalue())
            images.append(dict(id=key, name=title, file=file))
        archive.writestr("manifest.json", json.dumps(dict(pack=name, images=images)))
    return sticker
