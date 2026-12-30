# Desktop typefaces

These four fonts are distributed under the SIL Open Font License 1.1. Each
family has a distinct application name to avoid matching a different release
installed on the host. CM1B loads them privately and offline.

| Family | Original fonts | Copyright and license |
| --- | --- | --- |
| CM1B Sans | [Selawik 1.01](https://github.com/microsoft/Selawik/releases/download/1.01/Selawik_Release.zip), `selawk.ttf` and `selawkb.ttf` | [Microsoft](../../../../licenses/fonts/Selawik-OFL.txt) |
| CM1B Serif | [Gelasio Regular 1.008](https://github.com/SorkinType/Gelasio/blob/2c0540285e823e996a5276223807e2175515daae/fonts/ttf/Gelasio-Regular.ttf) | [Gelasio Project Authors](../../../../licenses/fonts/Gelasio-OFL.txt) |
| CM1B Mono | [Cousine Regular 1.241](https://github.com/google/fonts/blob/ab75f7cf3e87c9ba8663f431f2ee4279c6406ee3/ofl/cousine/Cousine-Regular.ttf) | [Cousine Project Authors](../../../../licenses/fonts/Cousine-OFL.txt) |

The builds retain the original text outlines and advances. They align
the vertical metrics used by GDI, Core Text and FreeType, leaving room for
Turkish capitals and descenders. The Sans and Serif builds also use the
[Cousine](../../../../licenses/fonts/Cousine-OFL.txt) outlines for missing interface symbols.

## Reproduce the files

In a separate working directory, place the four original fonts next to this
script. Save the block as `build.py` and run
`uv run --no-project --with fonttools==4.69.1 python build.py`.
FontTools is only needed when rebuilding the assets.

```python
from pathlib import Path
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

source = Path(".")
symbols = TTFont(source / "Cousine-Regular.ttf")

for file, family, ascent, descent in [
    ("selawk.ttf", "CM1B Sans", 2210, 514),
    ("selawkb.ttf", "CM1B Sans", 2210, 514),
    ("Gelasio-Regular.ttf", "CM1B Serif", 2016, 544),
    ("Cousine-Regular.ttf", "CM1B Mono", 1960, 550),
]:
    face = TTFont(source / file, recalcTimestamp=False)
    assert face["head"].unitsPerEm == 2048
    names = face["name"]
    style = names.getDebugName(2)
    stem = family.replace(" ", "") + "-" + style
    labels = {1: family, 3: stem + "-1", 4: family + " " + style, 6: stem}
    if family != "CM1B Mono":
        labels[0] = names.getDebugName(0) + " / " + symbols["name"].getDebugName(0)
    for record in names.names:
        if record.nameID in labels:
            record.string = labels[record.nameID].encode(record.getEncoding())
    hhea, os2 = face["hhea"], face["OS/2"]
    hhea.ascent = os2.sTypoAscender = os2.usWinAscent = ascent
    hhea.descent = os2.sTypoDescender = -descent
    os2.usWinDescent = descent
    hhea.lineGap = os2.sTypoLineGap = 0
    for code in map(ord, "←→─●"):
        if code in face.getBestCmap():
            continue
        glyph = symbols.getBestCmap()[code]
        name = "cm1b" + str(code)
        pen = TTGlyphPen(None)
        symbols.getGlyphSet()[glyph].draw(pen)
        face["glyf"][name] = pen.glyph()
        face["hmtx"][name] = symbols["hmtx"][glyph]
        for table in face["cmap"].tables:
            if table.isUnicode():
                table.cmap[code] = name
    face.save(stem + ".ttf")
```
