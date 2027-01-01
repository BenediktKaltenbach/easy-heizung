"""Lädt mein_haus.py, wenn es das gibt, sonst das Beispielhaus."""

import importlib
import importlib.util
import os

_name = os.environ.get("EASY_HAUS") or ("mein_haus" if importlib.util.find_spec("mein_haus") else "beispielhaus")
BEISPIEL = _name == "beispielhaus"
daten = importlib.import_module(_name)
