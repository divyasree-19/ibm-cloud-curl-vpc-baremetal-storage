"""
Runs one of the existing pricing scripts exactly as `python script.py` would,
but echoes every answer read from stdin next to its prompt, so the captured
output reads like a terminal session.

Usage: python runner.py <path/to/script.py>   (answers are piped on stdin)
"""
import builtins
import os
import runpy
import sys


def _echo_input(prompt=""):
    sys.stdout.write(str(prompt))
    line = sys.stdin.readline()
    if not line:
        raise EOFError("script asked for more input than the form provided")
    answer = line.rstrip("\n")
    sys.stdout.write(answer + "\n")
    sys.stdout.flush()
    return answer


def main():
    script = os.path.abspath(sys.argv[1])
    script_dir = os.path.dirname(script)
    os.chdir(script_dir)              # so load_dotenv() finds that folder's .env
    sys.path.insert(0, script_dir)    # so local imports in the script still work
    sys.argv = [script]
    builtins.input = _echo_input
    runpy.run_path(script, run_name="__main__")


if __name__ == "__main__":
    main()
