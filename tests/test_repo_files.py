"""Checks the files the HACS catalog and Home Assistant read, offline.

hassfest and the HACS action check these in CI too; these catch the same
mistakes locally, before a push.
"""

import json
import pathlib
import re
import struct
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components" / "izone_local"


def load(path: pathlib.Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class RepoFiles(unittest.TestCase):
    def test_manifest(self) -> None:
        manifest = load(COMPONENT / "manifest.json")
        for key in (
            "domain",
            "name",
            "codeowners",
            "documentation",
            "issue_tracker",
            "version",
        ):
            self.assertTrue(manifest.get(key), key)
        self.assertEqual(manifest["domain"], COMPONENT.name)
        # hassfest: domain, name, then the rest in alphabetical order.
        keys = list(manifest)
        self.assertEqual(keys[:2], ["domain", "name"])
        self.assertEqual(keys[2:], sorted(keys[2:]))
        self.assertRegex(manifest["version"], r"^\d+\.\d+\.\d+$")
        self.assertTrue(1 <= len(manifest.get("categories", [None])) <= 3)

    def test_hacs_json(self) -> None:
        hacs = load(ROOT / "hacs.json")
        self.assertTrue(hacs.get("name"))
        self.assertRegex(hacs.get("homeassistant", ""), r"^\d{4}\.\d+\.\d+$")

    def test_translations_match_strings(self) -> None:
        # Custom integrations are translated from translations/en.json;
        # strings.json is what the tests read. They must not drift apart.
        self.assertEqual(
            load(COMPONENT / "strings.json"),
            load(COMPONENT / "translations" / "en.json"),
        )

    def test_every_icon_has_a_translated_entity(self) -> None:
        strings = load(COMPONENT / "strings.json").get("entity", {})
        icons = load(COMPONENT / "icons.json").get("entity", {})
        for platform, entities in icons.items():
            for key in entities:
                with self.subTest(f"{platform}.{key}"):
                    self.assertIn(key, strings.get(platform, {}))

    def test_brand_icons(self) -> None:
        for name, size in (("icon.png", 256), ("icon@2x.png", 512)):
            with self.subTest(name):
                data = (COMPONENT / "brand" / name).read_bytes()
                self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
                self.assertEqual(struct.unpack(">II", data[16:24]), (size, size))

    def test_readme_links_this_repository(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        manifest = load(COMPONENT / "manifest.json")
        repo = re.sub(r"^https://github.com/", "", manifest["documentation"])
        self.assertIn(f"owner={repo.split('/')[0]}", readme)
        self.assertIn(f"repository={repo.split('/')[1]}", readme)


if __name__ == "__main__":
    unittest.main()
