#!/usr/bin/env python3
"""
Run all RAG tests - executable directly with python3

Usage:
    python3 run_all_tests.py                    # Run all tests
    python3 run_all_tests.py -v                 # Verbose
    python3 run_all_tests.py -k acl_filter      # Run specific test file
    python3 run_all_tests.py --coverage         # With coverage
"""

import sys
import subprocess
from pathlib import Path

def run_tests(args=None):
    """Run pytest with configured options"""
    test_dir = Path(__file__).parent
    
    cmd = [
        "python3", "-m", "pytest",
        str(test_dir),
        "-v",
        "--tb=short",
        "--strict-markers",
    ]
    
    if args:
        cmd.extend(args)
    
    print(f"Running: {' '.join(cmd)}")
    result = subprocess.run(cmd, cwd=test_dir.parent)
    return result.returncode

if __name__ == "__main__":
    # Allow passing pytest args
    # Usage: python3 run_all_tests.py -v -k test_acl_filter
    cli_args = sys.argv[1:] if len(sys.argv) > 1 else []
    sys.exit(run_tests(cli_args))