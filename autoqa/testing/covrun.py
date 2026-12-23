"""Runs a Python web app under coverage, and writes coverage data whenever asked.

Used by AppServer when coverage is on:  python -m autoqa.testing.covrun --data F --source DIR -m shop.app --port N
To ask for a dump, AppServer creates the file F + ".request"; this process saves the data and deletes it.
(A file is used instead of a signal so it works on Windows, macOS and Linux.)
"""
import argparse
import atexit
import os
import runpy
import sys
import threading
import time

import coverage


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--source", action="append", default=[])
    ap.add_argument("-m", dest="module", required=True)
    args, rest = ap.parse_known_args()
    cov = coverage.Coverage(data_file=args.data, source=args.source or None)
    cov.start()
    request = args.data + ".request"

    def watch():
        while True:
            if os.path.exists(request):
                cov.save()
                try:
                    os.remove(request)
                except OSError:
                    pass
            time.sleep(0.1)

    threading.Thread(target=watch, daemon=True).start()
    atexit.register(lambda: (cov.stop(), cov.save()))
    sys.argv = [args.module] + rest
    runpy.run_module(args.module, run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
