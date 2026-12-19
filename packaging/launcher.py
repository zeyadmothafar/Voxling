"""The entry point of the packaged Voxling.exe and voxling-cli.exe (see voxling.spec)."""
from voxling.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
