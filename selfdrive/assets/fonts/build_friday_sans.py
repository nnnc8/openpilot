#!/usr/bin/env python3
"""Builds the two fonts of the device interface: Chinese from Noto Sans CJK TC, Latin and digits from Inter.

Run it again when the interface needs a character that the fonts lack. It takes about a minute, needs
fonttools and the Noto Sans CJK collections (Ubuntu package fonts-noto-cjk), and writes next to itself.
"""
import subprocess
from pathlib import Path

from fontTools import subset
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTCollection, TTFont

NOTO = "/usr/share/fonts/opentype/noto/NotoSansCJK-{}.ttc"
FONTS = Path(__file__).resolve().parent
REPO = FONTS.parents[2]
UPEM = 1000
# (our style, Noto weight, Inter weight, weight class)
STYLES = [("Medium", "Medium", "Medium", 500), ("Bold", "Bold", "SemiBold", 700)]


def charset() -> set[int]:
  chars: set[str] = set()
  # Big5 punctuation and level 1, the 5401 characters in common use
  for hi in range(0xA1, 0xC7):
    for lo in (*range(0x40, 0x7F), *range(0xA1, 0xFF)):
      try:
        chars.update(bytes([hi, lo]).decode("big5"))
      except UnicodeDecodeError:
        pass
  # everything the repository itself can show
  files = subprocess.check_output(["git", "-C", str(REPO), "ls-files", "selfdrive", "system", "top", "common", "*.md"], text=True)
  for name in files.splitlines():
    path = REPO / name
    if path.suffix in (".cc", ".h", ".py", ".ts", ".json", ".html", ".js", ".md") and path.is_file():
      try:
        chars.update(path.read_text(encoding="utf8"))
      except UnicodeDecodeError:
        pass
  return {ord(c) for c in chars if ord(c) >= 0x20}


def tabular_digits(inter: TTFont) -> dict[str, str]:
  """Digits of equal width, so that changing numbers don't shift"""
  mapping: dict[str, str] = {}
  gsub = inter["GSUB"].table
  for record in gsub.FeatureList.FeatureRecord:
    if record.FeatureTag == "tnum":
      for index in record.Feature.LookupListIndex:
        for subtable in gsub.LookupList.Lookup[index].SubTable:
          subtable = getattr(subtable, "ExtSubTable", subtable)
          mapping.update(getattr(subtable, "mapping", {}))
  return mapping


def build(style: str, noto_weight: str, inter_weight: str, weight_class: int, chars: set[int]) -> None:
  noto = next(f for f in TTCollection(NOTO.format(noto_weight)).fonts if f["name"].getDebugName(1).startswith("Noto Sans CJK TC"))
  inter = TTFont(FONTS / f"Inter-{inter_weight}.ttf")
  inter_cmap = inter.getBestCmap()
  # Dashes and ellipses stay full width, as Chinese text needs them
  latin = {c for c in inter_cmap if 0x20 <= c < 0x250 or c in (0x2013, 0x2022, 0x2190, 0x2191, 0x2192, 0x2193, 0x2212)}

  options = subset.Options()
  options.layout_features = []
  options.notdef_outline = True
  options.hinting = False
  options.desubroutinize = True
  options.drop_tables += ["GSUB", "GPOS", "GDEF", "BASE", "VORG", "vhea", "vmtx", "DSIG"]
  subsetter = subset.Subsetter(options)
  subsetter.populate(unicodes=chars - latin)
  subsetter.subset(noto)

  cmap = dict(noto.getBestCmap())
  order = list(noto.getGlyphOrder())
  glyphs, advances = {}, {}
  noto_glyphs = noto.getGlyphSet()
  for name in order:
    pen = TTGlyphPen(None)
    noto_glyphs[name].draw(Cu2QuPen(pen, 1.0, reverse_direction=True))
    glyphs[name] = pen.glyph()
    advances[name] = noto["hmtx"][name][0]

  scale = UPEM / inter["head"].unitsPerEm
  inter_glyphs = inter.getGlyphSet()
  digits = tabular_digits(inter)
  for char in sorted(latin):
    source = inter_cmap[char]
    if chr(char) in "0123456789":
      source = digits.get(source, source)
    name = f"i{char:04X}"
    recording = DecomposingRecordingPen(inter_glyphs)
    inter_glyphs[source].draw(recording)
    pen = TTGlyphPen(None)
    recording.replay(TransformPen(pen, (scale, 0, 0, scale, 0, 0)))
    glyphs[name] = pen.glyph()
    advances[name] = round(inter["hmtx"][source][0] * scale)
    cmap[char] = name
    order.append(name)

  bold = style == "Bold"
  font = FontBuilder(UPEM, isTTF=True)
  font.setupGlyphOrder(order)
  font.setupCharacterMap(cmap)
  font.setupGlyf(glyphs)
  font.setupHorizontalMetrics({g: (advances[g], getattr(font.font["glyf"][g], "xMin", 0)) for g in order})
  # Close to Inter's line height, and the same for lines with and without Chinese
  font.setupHorizontalHeader(ascent=960, descent=-250)
  font.setupNameTable({
    "familyName": "FRIDAY Sans",
    "styleName": style,
    "uniqueFontIdentifier": f"FRIDAY Sans {style} 1.0",
    "fullName": f"FRIDAY Sans {style}",
    "psName": f"FRIDAYSans-{style}",
    "version": "Version 1.0",
    "copyright": "Copyright 2014-2021 Adobe (http://www.adobe.com/). Copyright 2016-2020 The Inter Project Authors " +
                 "(https://github.com/rsms/inter). Modified: subset, converted and merged.",
    "licenseDescription": "This Font Software is licensed under the SIL Open Font License, Version 1.1.",
    "licenseInfoURL": "https://openfontlicense.org",
  })
  font.setupOS2(sTypoAscender=960, sTypoDescender=-250, sTypoLineGap=0, usWinAscent=1000, usWinDescent=300, usWeightClass=weight_class,
                fsSelection=0x20 if bold else 0x40, sCapHeight=727, sxHeight=546, achVendID="FRDY")
  font.font["OS/2"].recalcUnicodeRanges(font.font)
  font.font["head"].macStyle = int(bold)
  font.setupPost(keepGlyphNames=False)

  out = FONTS / f"FRIDAYSans-{style}.ttf"
  font.save(out)
  print(f"{out.name}: {len(cmap)} characters, {out.stat().st_size / 1e6:.2f} MB")


if __name__ == "__main__":
  charset_ = charset()
  for style_args in STYLES:
    build(*style_args, charset_)
