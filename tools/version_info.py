"""Writes a PyInstaller version-resource file (the exe's Properties > Details).

    python tools/version_info.py <out-file> [<original-filename>]
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from chromecast_audio import APP_NAME, COMPANY, COPYRIGHT, __version__  # noqa: E402

TEMPLATE = """# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(filevers={v}, prodvers={v}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', {company!r}),
      StringStruct('FileDescription', {name!r}),
      StringStruct('FileVersion', {version!r}),
      StringStruct('InternalName', 'ChromecastAudio'),
      StringStruct('LegalCopyright', {copyright!r}),
      StringStruct('OriginalFilename', {original!r}),
      StringStruct('ProductName', {name!r}),
      StringStruct('ProductVersion', {version!r})])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


def main() -> None:
    out = sys.argv[1]
    original = sys.argv[2] if len(sys.argv) > 2 else f"{APP_NAME}.exe"
    parts = [int(p) for p in __version__.split(".")[:3]]
    v = tuple(parts + [0] * (4 - len(parts)))
    with open(out, "w", encoding="utf-8") as f:
        f.write(TEMPLATE.format(v=v, company=COMPANY, name=APP_NAME, version=__version__,
                                copyright=COPYRIGHT, original=original))


if __name__ == "__main__":
    main()
