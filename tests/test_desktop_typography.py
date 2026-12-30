"""Type and scaling contracts for the desktop package."""
from pathlib import Path
import unittest
from unittest.mock import patch

from PIL import ImageFont

try:
    import tkinter as tk
except ImportError:
    tk = None
else:
    from tkinter import font, ttk
    from cm1b_install.desktop.typography import FACES, FONTS, Typography, layout_scale


class DesktopFontAssetTests(unittest.TestCase):
    def test_turkish_labels_and_symbols_fit_each_face(self):
        assets = Path(__file__).resolve().parents[1] / "cm1b_install/desktop/assets/fonts"
        faces = {
            "CM1BSans-Regular.ttf": ("CM1B Sans", "Regular"),
            "CM1BSans-Bold.ttf": ("CM1B Sans", "Bold"),
            "CM1BSerif-Regular.ttf": ("CM1B Serif", "Regular"),
            "CM1BMono-Regular.ttf": ("CM1B Mono", "Regular"),
        }
        for name, expected in faces.items():
            with self.subTest(name=name):
                data = str(assets / name)
                face = ImageFont.truetype(data, 24)
                self.assertEqual(face.getname(), expected)
                missing = bytes(face.getmask("\u0378"))
                for letter in "ÇĞİÖŞÜçğıöşü←→─●…":
                    self.assertNotEqual(bytes(face.getmask(letter)), missing, letter)
                for pixels in (11, 12, 13, 14, 15, 16, 17, 20, 25, 33, 40, 50, 60):
                    face = ImageFont.truetype(data, pixels)
                    _, top, _, bottom = face.getbbox("ĞİÇŞÖÜçşüğÄjpgy")
                    self.assertGreaterEqual(top, 0, pixels)
                    self.assertLessEqual(bottom, sum(face.getmetrics()), pixels)


@unittest.skipIf(tk is None, "Tk is unavailable")
class DesktopTypographyTests(unittest.TestCase):
    def test_logical_dimensions_and_text_match_windows_at_each_scale(self):
        typography = Typography(self.root())
        for system, dpi, scale in (
            ("aqua", 72, 1), ("aqua", 144, 1), ("x11", 96, 1), ("x11", 100, 1),
            ("x11", 120, 1.25), ("win32", 96, 1), ("win32", 120, 1.25),
            ("win32", 144, 1.5), ("x11", 192, 2),
        ):
            with self.subTest(system=system, dpi=dpi):
                typography.scale = layout_scale(system, dpi / 72)
                typography.aqua = system == "aqua"
                self.assertEqual(typography.scale, scale)
                pixels = {1: 13, 1.25: 17, 1.5: 20, 2: 27}[scale]
                for version in (8.6, 9.0):
                    with patch("cm1b_install.desktop.typography.TkVersion", version):
                        expected = (10 if version >= 9 else pixels) if system == "aqua" else -pixels
                        self.assertEqual(typography.face(10)[1], expected)

    def test_aqua_renders_body_text_at_the_windows_logical_size(self):
        root = self.root()
        typography = Typography(root)
        if not typography.aqua:
            self.skipTest("Aqua font metrics")
        sample = "MMMMMMMMMM"
        reference = ImageFont.truetype(str(FONTS / "CM1BSans-Regular.ttf"), 13)
        actual = root.tk.call("font", "measure", typography.face(10), sample)
        # Allow one logical pixel of glyph rounding, but not a second 4/3 conversion.
        self.assertAlmostEqual(int(actual), reference.getlength(sample), delta=len(sample))

    def root(self):
        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"No Tk display: {error}")
        root.withdraw()
        self.addCleanup(root.destroy)
        return root

    def test_private_fonts_reach_tk_native_and_ttk_controls(self):
        root = self.root()
        typography = Typography(root)
        self.assertEqual({p.name for p in FONTS.glob("*.ttf")}, set(FACES))
        self.assertEqual(typography.family, "CM1B Sans")
        self.assertEqual(typography.display_family, "CM1B Serif")
        self.assertEqual(typography.mono_family, "CM1B Mono")
        for face, family in ((typography.face(10), "CM1B Sans"), (typography.face(18, display=True), "CM1B Serif"),
                             ("TkFixedFont", "CM1B Mono"), (ttk.Entry(root).cget("font"), "CM1B Sans"),
                             (ttk.Combobox(root).cget("font"), "CM1B Sans")):
            self.assertEqual(font.Font(root=root, font=face).actual("family"), family)
        self.assertEqual(font.Font(root=root, font=typography.face(10, bold=True)).actual("weight"), "bold")

    def test_unavailable_private_faces_use_readable_system_fallbacks(self):
        root = self.root()
        with patch("cm1b_install.desktop.typography.register_fonts"), \
                patch.object(font, "families", return_value=["Segoe UI", "Georgia", "Courier New"]):
            typography = Typography(root)
        self.assertEqual((typography.family, typography.display_family, typography.mono_family),
                         ("Segoe UI", "Georgia", "Courier New"))
