import sys
from pathlib import Path

PLANNER = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PLANNER / "src"))
sys.path.insert(0, str(PLANNER / "speech"))
