"""Offline tests for the parsing logic. Run: python3 -m unittest -v (from this folder)."""
import unittest

import find_bound_script as f

S = "1AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
SC = "1BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"


class ParseId(unittest.TestCase):
    def test_bare(self):
        self.assertEqual(f.parse_id(S), S)

    def test_sheet_link(self):
        self.assertEqual(f.parse_id(f"https://docs.google.com/spreadsheets/d/{S}/edit?gid=0#gid=0"), S)

    def test_doc_link_with_user(self):
        self.assertEqual(f.parse_id(f"https://docs.google.com/document/u/1/d/{S}/edit?tab=t.0"), S)

    def test_open_id_link(self):
        self.assertEqual(f.parse_id(f"https://drive.google.com/open?id={S}"), S)

    def test_garbage(self):
        self.assertIsNone(f.parse_id("not an id"))
        self.assertIsNone(f.parse_id("short_id"))


class ExtractStart(unittest.TestCase):
    PAGE = ('..."maestro_container_token":"X","maestro_script_editor_uri":"https://script.google.com/a/'
            'example.com/macros/u/0/start?mid\\u003dABC-_123\\u0026uiv\\u003d2","docs-mae-xt":"Tok_1:179"...')

    def test_extract(self):
        uri, em = f.extract_start(self.PAGE)
        self.assertEqual(uri, "https://script.google.com/a/example.com/macros/u/0/start?mid=ABC-_123&uiv=2")
        self.assertEqual(em, "Tok_1:179")

    def test_missing(self):
        self.assertEqual(f.extract_start("<html>nothing</html>"), (None, None))

    def test_normalize_org_form(self):
        uri, _ = f.extract_start(self.PAGE)
        self.assertEqual(f.normalize_start(uri), "https://script.google.com/macros/u/0/start?mid=ABC-_123&uiv=2")

    def test_normalize_rejects_other_hosts(self):
        with self.assertRaises(ValueError):
            f.normalize_start("https://evil.example/macros/u/0/start?mid=1")

    def test_emtoken(self):
        self.assertTrue(f.with_emtoken("https://x/start?mid=1", "a:b").endswith("&emtoken=a%3Ab"))
        self.assertEqual(f.with_emtoken("https://x/start?mid=1", None), "https://x/start?mid=1")


class ClassifyLocation(unittest.TestCase):
    def test_d_form(self):
        self.assertEqual(f.classify_location(f"https://script.google.com/u/0/d/{SC}/edit?mid=Q"), ("found", SC))

    def test_projects_form(self):
        self.assertEqual(f.classify_location(f"https://script.google.com/home/projects/{SC}/edit"), ("found", SC))

    def test_create(self):
        self.assertEqual(f.classify_location("https://script.google.com/u/0/create?mid=Q"), ("no_bound_script", None))

    def test_login(self):
        self.assertEqual(f.classify_location("https://accounts.google.com/ServiceLogin?x"),
                         ("clasp_login_rejected", None))

    def test_mid_rejected(self):
        self.assertEqual(f.classify_location("https://www.google.com/script/start"), ("mid_rejected", None))

    def test_unknown(self):
        self.assertEqual(f.classify_location("https://example.com/"), ("unexpected_redirect", None))


class SafetyGuard(unittest.TestCase):
    def test_refuses_create(self):
        with self.assertRaises(RuntimeError):
            f.http_get("https://script.google.com/u/0/create?mid=Q", None)
        with self.assertRaises(RuntimeError):
            f.http_get("https://script.google.com/home/projects/create?parentId=x", None)


if __name__ == "__main__":
    unittest.main()
