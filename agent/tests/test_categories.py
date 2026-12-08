"""Tests for categories.py. Run from agent/:  python3 -m unittest discover -s tests -v"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import categories as c  # noqa: E402


class FromHsn(unittest.TestCase):
    def test_placeholders_mean_no_hsn(self):
        for v in (None, "", "0", "00", "0000", "00000000", "  00 ", "0.0"):
            self.assertIsNone(c.from_hsn(v), repr(v))

    def test_chapter(self):
        self.assertEqual(c.from_hsn("33049990"), c.PERSONAL)
        self.assertEqual(c.from_hsn("1006"), c.STAPLES)
        self.assertEqual(c.from_hsn("15"), c.OIL)

    def test_heading_beats_chapter(self):
        self.assertEqual(c.from_hsn("09021010"), c.TEA)      # tea, not masala
        self.assertEqual(c.from_hsn("09041100"), c.MASALA)   # pepper
        self.assertEqual(c.from_hsn("04059020"), c.OIL)      # ghee, not dairy
        self.assertEqual(c.from_hsn("19053100"), c.BISCUITS)
        self.assertEqual(c.from_hsn("19023010"), c.READY)    # noodles
        self.assertEqual(c.from_hsn("34022010"), c.HOME)     # detergent
        self.assertEqual(c.from_hsn("34011110"), c.PERSONAL) # bath soap
        self.assertEqual(c.from_hsn("17049020"), c.SWEETS)
        self.assertEqual(c.from_hsn("12024210"), c.DRY_FRUITS)

    def test_six_digit_beats_heading(self):
        self.assertEqual(c.from_hsn("33074100"), c.POOJA)    # agarbatti
        self.assertEqual(c.from_hsn("33072000"), c.PERSONAL) # deodorant
        self.assertEqual(c.from_hsn("34012000"), c.HOME)     # laundry soap

    def test_dots_and_spaces_ignored(self):
        self.assertEqual(c.from_hsn("0902.10"), c.TEA)
        self.assertEqual(c.from_hsn(" 3306 10 20 "), c.PERSONAL)

    def test_numeric_input(self):
        self.assertEqual(c.from_hsn(33051090), c.PERSONAL)

    def test_unknown_chapter(self):
        self.assertIsNone(c.from_hsn("99"))
        self.assertIsNone(c.from_hsn("5"))


class FromTocName(unittest.TestCase):
    def test_known_names_and_typos(self):
        self.assertEqual(c.from_toc_name("PERSONAL CARE"), c.PERSONAL)
        self.assertEqual(c.from_toc_name("TOOTHPEST"), c.PERSONAL)
        self.assertEqual(c.from_toc_name("CLENNER"), c.HOME)
        self.assertEqual(c.from_toc_name("KETCHAP"), c.READY)

    def test_case_and_spaces(self):
        self.assertEqual(c.from_toc_name("  personal   care "), c.PERSONAL)

    def test_placeholders(self):
        for v in (None, "", "NA", "na", "-", "Q"):
            self.assertIsNone(c.from_toc_name(v), repr(v))

    def test_unknown_name(self):
        self.assertIsNone(c.from_toc_name("GHODASHAR"))


class FromKeywords(unittest.TestCase):
    CASES = {
        "SING KHARI 75GM": c.DRY_FRUITS,
        "KAJU C 250GM": c.DRY_FRUITS,
        "SUNTH 50GM": c.MASALA,
        "MUSLI 50GM": c.HEALTH,
        "KAMARKASH 20GM": c.HEALTH,
        "TATA SALT 1KG": c.SUGAR,
        "AASHIRVAAD ATTA 5KG": c.STAPLES,
        "TOOR DAL 1KG": c.STAPLES,
        "FORTUNE SOYABEAN OIL 1L": c.OIL,
        "WAGH BAKRI TEA 500GM": c.TEA,
        "PARLE G BISCUIT": c.BISCUITS,
        "BALAJI WAFERS 50GM": c.SNACKS,
        "MAGGI NOODLES 70G": c.READY,
        "COLGATE TOOTHPASTE 100G": c.PERSONAL,
        "SURF EXCEL 1KG": c.HOME,
        "CYCLE AGARBATTI": c.POOJA,
        "PAMPERS DIAPERS M": c.BABY,
        "AMUL BUTTER 100G": c.DAIRY,
        "DAIRY MILK 50G": c.DAIRY,  # "milk" matched first; owner can move it
        "THUMS UP 750ML": c.DRINKS,
        "CELLO PEN BLUE": c.STATIONERY,
    }

    def test_typical_items(self):
        for name, cat in self.CASES.items():
            self.assertEqual(c.from_keywords(name), cat, name)

    def test_real_items_from_others(self):
        cases = {
            "KISMISH BLACK SEEDLESS 100GM": c.DRY_FRUITS,
            "KHAREK C": c.DRY_FRUITS,
            "MAGAJTARI 50GM": c.DRY_FRUITS,
            "PUMPKIN SEEDS ROASTED 100GM": c.DRY_FRUITS,
            "DRIED BLUEBERRY": c.DRY_FRUITS,
            "AMCHUR 50GM": c.MASALA,
            "ELACHA 25GM": c.MASALA,
            "JAVANTRI": c.MASALA,
            "LASAN 500GM": c.MASALA,
            "M PAN SHOT 100GM": c.MUKHWAS,
            "M DRYFRUTS PAN 100GM": c.MUKHWAS,
            "SUNSILK SOFT AND SMOOTH 80 ML": c.PERSONAL,
            "LOREAL REVITALIFE 15ML": c.PERSONAL,
            "STREAX BURGUNDY 2": c.PERSONAL,
            "PARACHUT 1.2L": c.PERSONAL,
            "NYCIL GULAB 400GM": c.PERSONAL,
            "FARSI PURI 200 GM": c.SNACKS,
            "VVN CHAT PURI 200GM": c.SNACKS,
            "HALDIRAMS KACHORI 200GM": c.SNACKS,
            "BALAJI RATLAMI 10/-": c.SNACKS,
            "MORAIYA 200GM": c.STAPLES,
            "RAGI 1KG": c.STAPLES,
            "KALATHI 500GM HORSE GRAM": c.STAPLES,
            "HYFUN FRENCH FRIES 425GM": c.READY,
            "BOURN VITA 5/-": c.DRINKS,
            "EAGLE CANDLE 412 12N": c.POOJA,
            "RMD KASHMIRI 200GM": c.MASALA,
            "MYSORE SANDAL AGGARBATI 135GM": c.POOJA,
            "FK DISH GEL 300ML": c.HOME,
            "MUNAKKA 100GM": c.DRY_FRUITS,
            "GORKERI 500GM": c.READY,
        }
        for name, cat in cases.items():
            self.assertEqual(c.from_keywords(name), cat, name)

    def test_whole_words_only(self):
        # "rai" must not match "RAIN", "tel" must not match "HOTEL", "pen" not "PENCIL"-only logic
        self.assertIsNone(c.from_keywords("RAINCOAT"))
        self.assertIsNone(c.from_keywords("HOTEL KEY"))

    def test_punctuation_and_case(self):
        self.assertEqual(c.from_keywords("haldi-powder (200g)"), c.MASALA)
        self.assertEqual(c.from_keywords("Toor.Dal"), c.STAPLES)

    def test_generic_words_do_not_pull_into_personal_care(self):
        self.assertEqual(c.from_keywords("MARCHU POWDER 500GM"), c.MASALA)
        self.assertEqual(c.from_keywords("DHANA JEERU POWDER"), c.MASALA)
        self.assertNotEqual(c.from_keywords("GINGER GARLIC PASTE"), c.PERSONAL)

    def test_masala_beats_staples_words(self):
        self.assertEqual(c.from_keywords("CHANA MASALA 100G"), c.MASALA)
        self.assertEqual(c.from_keywords("CHANA DAL 1KG"), c.STAPLES)

    def test_nothing_matches(self):
        self.assertIsNone(c.from_keywords("XYZ 123"))
        self.assertIsNone(c.from_keywords(""))
        self.assertIsNone(c.from_keywords(None))

    def test_gujarati_script_does_not_crash(self):
        self.assertIsNone(c.from_keywords("સીંગ ખારી"))


class Categorize(unittest.TestCase):
    def test_toc_category_wins(self):
        self.assertEqual(c.categorize("COLGATE PASTE", hsn="09021010", toc_group="PERSONAL CARE"),
                         c.PERSONAL)

    def test_hsn_beats_keywords(self):
        # Name says "oil" (hair oil) but HSN 3305 says personal care.
        self.assertEqual(c.categorize("PARACHUTE COCONUT OIL", hsn="33059011"), c.PERSONAL)

    def test_keywords_when_no_hsn(self):
        self.assertEqual(c.categorize("TOOR DAL 1KG", hsn="00"), c.STAPLES)

    def test_unknown_toc_name_falls_through(self):
        self.assertEqual(c.categorize("TOOR DAL", hsn="0", toc_group="GHODASHAR"), c.STAPLES)

    def test_always_returns_a_category(self):
        self.assertEqual(c.categorize("XXXX"), c.OTHERS)
        self.assertEqual(c.categorize(""), c.OTHERS)

    def test_every_result_is_a_known_category(self):
        known = set(c.ALL)
        for v in list(c.HSN6.values()) + list(c.HSN4.values()) + list(c.HSN2.values()) \
                + list(c.TOC_NAMES.values()) + [cat for cat, _ in c.KEYWORDS]:
            self.assertIn(v, known)


if __name__ == "__main__":
    unittest.main()
