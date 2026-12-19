"""Make-style single-translation-unit frontend for the silkcc command."""
import os
import subprocess
import sys

ROOT = os.environ.get('SILK_C_COMP_HOME', '').strip() or os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(ROOT)
DEFAULTS = {
    "SOURCE": "kilo.c",
    "TARGET": "silk-os",
    "OUTPUT": "kilo.silk",
    "INCLUDE_DIRS": "",
    "RAM": "",
    "DISPATCH": "",
}


def main(argv):
    if argv and argv[0].lower() == "make":
        argv = argv[1:]
    values = dict(DEFAULTS)
    for item in argv:
        if "=" not in item:
            print(f"error: expected NAME=VALUE, got {item!r}", file=sys.stderr)
            return 2
        key, value = item.split("=", 1)
        key = key.upper()
        if key not in values:
            print(f"error: unknown build setting {key}", file=sys.stderr)
            return 2
        values[key] = value

    source = values["SOURCE"]
    if os.path.basename(source).lower() == "cmakelists.txt" or not source.lower().endswith(".c"):
        print(
            f"error: SOURCE={source} is not a C source file; CMakeLists.txt describes a project and cannot be compiled as C",
            file=sys.stderr,
        )
        return 2
    if not os.path.isfile(source):
        print(f"error: C source not found: {source}", file=sys.stderr)
        return 2

    command = [
        sys.executable,
        os.path.join(ROOT, "silkcc.py"),
        source,
        "--target",
        values["TARGET"],
        "-I",
        os.path.join(ROOT, "include"),
        "-o",
        values["OUTPUT"],
    ]
    if values["RAM"]:
        command.extend(["--ram", values["RAM"]])
    if values["DISPATCH"]:
        command.extend(["--dispatch", values["DISPATCH"]])
    if values["INCLUDE_DIRS"]:
        for path in values["INCLUDE_DIRS"].split(";"):
            if path:
                command.extend(["-I", path])
    return subprocess.run(command).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
