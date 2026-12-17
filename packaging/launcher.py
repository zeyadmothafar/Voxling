"""The entry point of the packaged Vayke.exe and vayke-cli.exe (see vayke.spec)."""
from vayke.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
