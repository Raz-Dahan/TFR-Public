"""Rotate PDF: page logic and safe saving. PdfCraft tests are skipped without it."""

import copy
import os
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import TFR
import flyout
import pdf_rotate
import rotate_dialog
import TFR as settings
from pdf_rotate import LANDSCAPE, PORTRAIT, Pages

HAS_PDFCRAFT = pdf_rotate.find_cli() is not None


def make_pdf(path, pages):
    """A PDF of blank pages: (width, height, angle)."""
    objects = ["<</Type/Catalog/Pages 2 0 R>>",
               "<</Type/Pages/Count %d/Kids[%s]>>" % (
                   len(pages), " ".join(f"{i + 3} 0 R" for i in range(len(pages))))]
    objects += [f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 {w} {h}]/Rotate {angle}>>"
                for w, h, angle in pages]
    data, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(data))
        data += f"{number} 0 obj\n{body}\nendobj\n".encode()
    xref = len(data)
    data += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    data += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    data += (f"trailer\n<</Size {len(objects) + 1}/Root 1 0 R>>\n"
             f"startxref\n{xref}\n%%EOF\n").encode()
    path.write_bytes(data)


class RotateTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.pdf = self.folder / "שרטוט.pdf"

    def test_suggestion_and_text(self):
        self.assertEqual(Pages(3, 0, 3).suggested, PORTRAIT)
        self.assertEqual(Pages(3, 2, 1).suggested, PORTRAIT)
        self.assertEqual(Pages(3, 3, 0).suggested, LANDSCAPE)
        self.assertEqual(TFR.pages_text(Pages(1, 1, 0)), "1 page · portrait")
        self.assertEqual(TFR.pages_text(Pages(5, 2, 3)), "5 pages · 3 landscape, 2 portrait")
        self.assertEqual(TFR.pages_text(Pages(2, 0, 0)), "2 pages")

    def test_ending(self):
        updated = self.folder / "updated.pdf"
        self.pdf.write_bytes(b"original")
        updated.write_bytes(b"original+angles")
        pdf_rotate._add_ending(self.pdf, updated)
        self.assertEqual(self.pdf.read_bytes(), b"original+angles")
        updated.write_bytes(b"something else entirely")
        with self.assertRaises(pdf_rotate.PdfError):
            pdf_rotate._add_ending(self.pdf, updated)
        self.assertEqual(self.pdf.read_bytes(), b"original+angles")

    @unittest.skipUnless(HAS_PDFCRAFT, "PdfCraft is not installed")
    def test_mixed_pages(self):
        make_pdf(self.pdf, [(842, 595, 0), (595, 842, 0), (842, 595, 90), (595, 842, 270)])
        original = self.pdf.read_bytes()
        self.assertEqual(pdf_rotate.count_pages(self.pdf.as_posix()), Pages(4, 2, 2))
        self.assertEqual(pdf_rotate.rotate(str(self.pdf), PORTRAIT), 2)
        self.assertTrue(self.pdf.read_bytes().startswith(original))
        self.assertEqual(pdf_rotate.count_pages(str(self.pdf)), Pages(4, 4, 0))
        self.assertEqual(pdf_rotate.rotate(str(self.pdf), PORTRAIT), 0)
        self.assertEqual(pdf_rotate.rotate(str(self.pdf), LANDSCAPE), 4)
        self.assertEqual(pdf_rotate.count_pages(str(self.pdf)), Pages(4, 0, 4))

    @unittest.skipUnless(HAS_PDFCRAFT, "PdfCraft is not installed")
    def test_failures_change_nothing(self):
        make_pdf(self.pdf, [(842, 595, 0)])
        original = self.pdf.read_bytes()
        os.chmod(self.pdf, 0o444)
        try:
            with self.assertRaisesRegex(pdf_rotate.PdfError, "read-only"):
                pdf_rotate.rotate(str(self.pdf), PORTRAIT)
        finally:
            os.chmod(self.pdf, 0o666)
        self.assertEqual(self.pdf.read_bytes(), original)
        self.pdf.write_bytes(b"not a pdf")
        with self.assertRaises(pdf_rotate.PdfError):
            pdf_rotate.count_pages(str(self.pdf))

    def test_missing_pdfcraft(self):
        with patch.object(pdf_rotate, "find_cli", return_value=None):
            with self.assertRaisesRegex(pdf_rotate.PdfError, "not found"):
                pdf_rotate.count_pages(str(self.pdf))

    @patch("explorer.selected_files", return_value=[])
    def test_nothing_selected(self, _):
        app = TFR.TrayApp(copy.deepcopy(settings.DEFAULT_CONFIG))
        app.notify, app.call_in_ui = Mock(), Mock()
        app._ask_rotation()
        app.notify.assert_called_once()
        app.call_in_ui.assert_not_called()

    def test_result_goes_to_dialog(self):
        app = TFR.TrayApp(copy.deepcopy(settings.DEFAULT_CONFIG))
        app.notify, app.call_in_ui = Mock(), lambda func: func()
        dialog = Mock(is_open=True)
        with patch("pdf_rotate.rotate", side_effect=[2, 0, ValueError()]):
            app._rotate(["a.pdf"], PORTRAIT, dialog)
            dialog.finish.assert_called_with(True, "2 pages turned to portrait")
            app._rotate(["a.pdf"], PORTRAIT, dialog)
            dialog.finish.assert_called_with(True, "All pages are already portrait")
            app.notify.assert_not_called()
            dialog.is_open = False
            with self.assertLogs("TFR", "ERROR"):
                app._rotate(["a.pdf"], PORTRAIT, dialog)
            app.notify.assert_called_once()

    def test_dialog(self):
        flyout.enable_dpi_awareness()
        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.withdraw()

        def show(suggested):
            chosen = Mock(return_value=True)
            dialog = rotate_dialog.RotateDialog(
                root, flyout.theme_for("black"), "שרטוט ארוך מאוד " * 9 + ".pdf", "1 page",
                suggested, chosen)
            root.update()   # Let the focus arrive
            return chosen, dialog

        chosen, dialog = show(PORTRAIT)
        dialog.canvas.event_generate("<Return>")
        chosen.assert_called_once_with(PORTRAIT)
        self.assertEqual(dialog.state, "working")
        dialog.canvas.event_generate("<Return>")    # Waits: no second choice, no closing
        chosen.assert_called_once()
        self.assertTrue(dialog.is_open)

        # Gray at least WORKING_MS, green for DONE_MS, then closed
        def pump(ms):
            root.after(ms, root.quit)
            root.mainloop()

        with patch.multiple(rotate_dialog, WORKING_MS=200, DONE_MS=200):
            dialog._started = time.monotonic()
            dialog.finish(True, "1 page turned to portrait")
            pump(60)
            self.assertEqual(dialog.state, "working")
            pump(200)
            self.assertEqual(dialog.state, "done")
            pump(600)
            self.assertFalse(dialog.is_open)

            # A failure stays until it is closed
            chosen, dialog = show(PORTRAIT)
            dialog._choose(PORTRAIT)
            dialog.finish(False, "Could not rotate")
            pump(700)
            self.assertEqual(dialog.state, "failed")
            self.assertTrue(dialog.is_open)
            dialog.canvas.event_generate("<Escape>")
            self.assertFalse(dialog.is_open)

        # Closing while a timer waits, and a choice that could not start
        chosen, dialog = show(PORTRAIT)
        chosen.return_value = False
        dialog._choose(PORTRAIT)
        self.assertEqual(dialog.state, "asking")
        chosen.return_value = True
        dialog._choose(PORTRAIT)
        dialog.finish(True, "")
        dialog.close()
        self.assertIsNone(dialog._timer)

        chosen, dialog = show(PORTRAIT)
        dialog.canvas.event_generate("<Right>")
        self.assertEqual(dialog.selected, LANDSCAPE)
        dialog.canvas.event_generate("<Escape>")
        chosen.assert_not_called()
        self.assertFalse(dialog.is_open)

        chosen, dialog = show(PORTRAIT)
        x0, y0, x1, y1 = dialog._boxes[LANDSCAPE]
        event = Mock(x=(x0 + x1) // 2, y=(y0 + y1) // 2)
        dialog._on_press(event)
        dialog._on_release(event)
        chosen.assert_called_once_with(LANDSCAPE)


if __name__ == "__main__":
    unittest.main()
