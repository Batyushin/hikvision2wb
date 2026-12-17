import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(REPO_ROOT, "usr", "share", "hikvision2wb")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)
