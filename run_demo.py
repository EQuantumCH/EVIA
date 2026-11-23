"""Headless demo: python run_demo.py. Optional real model: python run_demo.py --ai."""
import argparse
import asyncio
import os
from pathlib import Path
from collections import Counter
from dotenv import load_dotenv
from audit_agent.core import load_demo
from audit_agent.agent import run_offline, run_adk
from audit_agent.report import export_zip

ROOT = Path(__file__).parent
load_dotenv(ROOT / ".env")
parser = argparse.ArgumentParser()
parser.add_argument("--ai", action="store_true", help="Send synthetic demo data to Gemini using GOOGLE_API_KEY.")
args = parser.parse_args()
case = load_demo(ROOT / "data" / "demo")
if args.ai:
    case = asyncio.run(run_adk(case, os.getenv("GEMINI_MODEL", "gemini-flash-latest"), os.getenv("GOOGLE_API_KEY", "")))
else:
    case = run_offline(case)
out = ROOT / "exports"
out.mkdir(exist_ok=True)
path = out / f"ITGC_{case.run_id[:8]}.zip"
path.write_bytes(export_zip(case))
print(dict(Counter(x["status"] for x in case.findings)))
print("Export:", path)
if case.agent_error:
    print(case.agent_error)
