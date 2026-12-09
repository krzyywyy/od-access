"""Build and validate the installable NVDA package using Python's standard library."""

import ast
import csv
import gettext
import html
import io
import re
import struct
from pathlib import Path
from string import Formatter
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).parent
ADDON = ROOT / "addon"
MANIFEST = ADDON / "manifest.ini"
PLUGIN = ADDON / "globalPlugins" / "odAccess"
CATALOGUES = ("translations-ui.txt", "translations-help.txt")
LOCALES = ("en", "pl", "de", "fr", "es", "it", "pt", "uk")
TITLE = "OD Access for OVHcloud"
DESCRIPTION = "Search for domains, review prices, place orders and follow their status at OVHcloud using NVDA."
DOCUMENTATION = (
    ("Install and open", "Install the .nvda-addon package and restart NVDA. Open OD Access from the Tools menu or press NVDA+Alt+D. You can change the shortcut in Input Gestures."),
    ("Connect OVHcloud", "In Account, open OVHcloud key creation and sign in on the OVHcloud site. Create the keys with the permissions supplied by the link. Copy the application key, application secret and consumer key into their fields and choose Save."),
    ("Search and register", "Type a full domain name, or type a name and a list of endings. Public prices are indicative. Connect your account to check exact availability. Choose a result, prepare the order and review the holder, registration period, total with tax and the terms."),
    ("Payment and order status", "Select the saved default method at confirmation to pay within the order, when it is offered. Otherwise, OD Access opens the OVHcloud order for payment in your browser. Use Orders to check status. Check the OVHcloud order history if checkout returned an uncertain result."),
    ("Account details and local data", "For domains that require additional registry information, provide it in Registration details. You can enter an existing OVHcloud holder contact ID. Windows protects saved API keys and the order list with encryption for your Windows user."),
)


def _sources():
    for path in sorted(PLUGIN.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path), feature_version=(3, 13))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.func.id != "_":
                continue
            yield node.args[0].value


def _format_fields(value):
    return sorted(name for _, name, _, _ in Formatter().parse(value) if name is not None)


def _catalogues():
    catalogues = {code: {} for code in LOCALES}
    for name in CATALOGUES:
        with (ROOT / name).open(encoding="utf-8", newline="") as file:
            reader = csv.reader(file, delimiter="|", quoting=csv.QUOTE_NONE)
            for line, row in enumerate(reader, 1):
                if not row:
                    continue
                if len(row) != len(LOCALES) or any(not item.strip() for item in row):
                    raise ValueError(f"{name}:{line}: expected a translation for each language")
                source = row[0]
                if source in catalogues["en"]:
                    raise ValueError(f"{name}:{line}: duplicated message {source!r}")
                for code, value in zip(LOCALES, row):
                    if _format_fields(value) != _format_fields(source):
                        raise ValueError(f"{name}:{line}: placeholders differ in {code}")
                    catalogues[code][source] = value
    expected = set(_sources()) | {DESCRIPTION} | {item for section in DOCUMENTATION for item in section}
    missing = expected - catalogues["en"].keys()
    extra = catalogues["en"].keys() - expected
    if missing or extra:
        raise ValueError(f"Missing translations: {sorted(missing)}\nUnused translations: {sorted(extra)}")
    return catalogues


def _mo(messages):
    english, translated = [], []
    ordered = sorted(messages.items())
    header = 7 * 4
    translation_table = header + 8 * len(ordered)
    text_offset = translation_table + 8 * len(ordered)
    source_bytes, target_bytes = bytearray(), bytearray()
    for source, target in ordered:
        original, translation = source.encode("utf-8"), target.encode("utf-8")
        english.extend((len(original), text_offset + len(source_bytes)))
        translated.extend((len(translation), len(target_bytes)))
        source_bytes.extend(original + b"\0")
        target_bytes.extend(translation + b"\0")
    for i in range(1, len(translated), 2):
        translated[i] += text_offset + len(source_bytes)
    numbers = (0x950412DE, 0, len(ordered), header, translation_table, 0, 0)
    tables = struct.pack(f"<{len(numbers) + len(english) + len(translated)}I", *numbers, *english, *translated)
    return tables + source_bytes + target_bytes


def _documentation(code, messages):
    escape = html.escape
    sections = "\n".join(
        f"<section><h2>{escape(messages[heading])}</h2><p>{escape(messages[body])}</p></section>"
        for heading, body in DOCUMENTATION
    )
    title = escape(messages[TITLE])
    return f"""<!doctype html>
<html lang="{code.replace('_', '-')}">
<head><meta charset="utf-8"><title>{title}</title></head>
<body><main>
<h1>{title}</h1>
{sections}
</main></body>
</html>
"""


def _write(archive, name, data):
    info = ZipInfo(name, date_time=(2026, 12, 8, 0, 0, 0))
    archive.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=9)


def build():
    catalogues = _catalogues()
    version = re.search(r'^version = "([^"]+)"$', MANIFEST.read_text(encoding="utf-8"), re.MULTILINE)[1]
    target = ROOT / f"od-access-{version}.nvda-addon"
    memory = io.BytesIO()
    with ZipFile(memory, "w") as archive:
        _write(archive, "LICENSE", (ROOT / "LICENSE").read_bytes())
        for path in sorted(ADDON.rglob("*")):
            if path.is_file() and (path.name == "manifest.ini" or path.suffix in {".py", ".md"}):
                _write(archive, path.relative_to(ADDON).as_posix(), path.read_bytes())
        runtime_codes = ("en", "pl", "de", "fr", "es", "it", "pt", "pt_BR", "pt_PT", "uk")
        for code in runtime_codes:
            messages = catalogues[code.split("_")[0]]
            _write(archive, f"doc/{code}/readme.html", _documentation(code, messages))
            if code == "en":
                continue
            manifest = f'summary = "{messages[TITLE]}"\ndescription = "{messages[DESCRIPTION]}"\n'
            _write(archive, f"locale/{code}/manifest.ini", manifest)
            entries = {"": "Content-Type: text/plain; charset=UTF-8\n"}
            entries.update({source: messages[source] for source in set(_sources())})
            data = _mo(entries)
            parsed = gettext.GNUTranslations(io.BytesIO(data))
            assert all(parsed.gettext(source) == translated for source, translated in entries.items() if source)
            _write(archive, f"locale/{code}/LC_MESSAGES/nvda.mo", data)
    with ZipFile(memory) as archive:
        assert archive.testzip() is None
    target.write_bytes(memory.getvalue())
    return target


if __name__ == "__main__":
    print(build())
