import io
import runpy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


class DrawingTests(unittest.TestCase):
    def test_configured_dimensions(self):
        path = Path(__file__).resolve().parents[1] / "engine" / "draw.py"
        with patch.object(sys, "stdin", io.StringIO('{"data":".","paths":[]}')):
            size = runpy.run_path(str(path))["_size"]
        for value in ("1024x1536", "1536x1024", "1024x1024"):
            self.assertEqual(size(value, False), value)
            self.assertEqual(size(value, True), "1024x1024")
        for value in ("", None, "123x456", []):
            self.assertEqual(size(value, False), "1024x1024")
