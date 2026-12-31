"""Run all offline suites in independent processes on any supported platform."""
import subprocess, sys
from pathlib import Path
ROOT=Path(__file__).resolve().parent.parent

def main():
    tests=sorted((ROOT/"tests").glob("test_*.py"),key=lambda p:(p.name!="test_catalog.py",p.name))
    if not tests:
        print("No test suites found",file=sys.stderr);return 1
    failed=[]
    for test in tests:
        print(f"\n=== {test.name} ===",flush=True)
        result=subprocess.run([sys.executable,str(test)],cwd=str(ROOT),timeout=240)
        if result.returncode:failed.append(test.name)
    print(f"\n{len(tests)-len(failed)}/{len(tests)} offline suites passed.")
    if failed: print("Failed:",", ".join(failed))
    return int(bool(failed))

if __name__=="__main__":sys.exit(main())
