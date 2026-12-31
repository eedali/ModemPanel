"""Every text the user can see has a translation in every language, and no translation is left over."""

import ast
import html
import json
import re
import unittest
from pathlib import Path

from panel import service, vendors
from panel.drivers import DRIVERS, huawei
from panel.presets import DNS_FILTERS, DNS_PROFILES, PRESETS

ROOT = Path(__file__).resolve().parent.parent
PLACEHOLDER = re.compile(r"\{(\w+)\}")


def python_strings() -> set[str]:
    """First argument of t("...") and @audited("...")."""
    found = set()
    for path in [*ROOT.glob("*.py"), *(ROOT / "panel").rglob("*.py")]:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("t", "audited") and node.args:
                if isinstance(node.args[0], ast.Constant):
                    found.add(node.args[0].value)
    return found


def page_strings() -> set[str]:
    """T("...") calls and elements with data-t."""
    page = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    found = {json.loads(f'"{m}"') for m in re.findall(r'\bT\("((?:[^"\\]|\\.)*)"', page)}
    found |= {html.unescape(m).strip() for m in re.findall(r"<[^<>]*\sdata-t>([^<]+)<", page)}
    return found


def data_strings() -> set[str]:
    """Texts that live in tables and are translated when they are shown."""
    found = set(DNS_FILTERS.values()) | {p["description"] for p in DNS_PROFILES.values()}
    found |= {p[k] for p in PRESETS for k in ("name", "description", "warning")}
    found |= set(vendors.DEVICE_TYPES) | set(service.POWER_MODES.values())
    found |= set(huawei.PROCESS_NAMES.values()) | set(huawei.GUEST_DURATIONS.values()) | set(huawei.DAY_NAMES.values())
    found |= {text for d in DRIVERS.values() for text in (d.models, d.login_hint)} | {DRIVERS["generic"].name}
    return found | {"scheduled task"}


def source_strings() -> set[str]:
    return (python_strings() | page_strings() | data_strings()) - {""}


class Translations(unittest.TestCase):
    def test_catalogs(self):
        source = source_strings()
        self.assertGreater(len(source), 250)
        for path in (ROOT / "locales").glob("*.json"):
            catalog = json.loads(path.read_text(encoding="utf-8"))
            with self.subTest(language=path.stem):
                self.assertEqual(sorted(source - catalog.keys()), [], "missing translations")
                self.assertEqual(sorted(catalog.keys() - source), [], "translations nobody uses")
                for text, translation in catalog.items():
                    self.assertTrue(translation.strip(), text)
                    self.assertEqual(sorted(PLACEHOLDER.findall(text)), sorted(PLACEHOLDER.findall(translation)), text)


if __name__ == "__main__":
    unittest.main()
