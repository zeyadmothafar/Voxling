"""`python -m vayke` and the old `vayke` / `vaykew` launchers: start Voxling."""
from __future__ import annotations


def main() -> int:
    from voxling.__main__ import main as voxling_main

    return voxling_main()


if __name__ == "__main__":
    raise SystemExit(main())
