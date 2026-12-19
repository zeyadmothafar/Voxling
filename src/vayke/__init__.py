"""Vayke is now Voxling: this name only forwards to ``voxling``.

Kept for what a source install made under the old name and still calls: a "start with Windows" entry
running ``pythonw -m vayke`` and the ``vayke`` / ``vaykew`` launchers an older ``pip install`` left in
the virtual environment. Voxling replaces that startup entry on its first start (ui.autostart).
Nothing in Voxling imports this package, and the Windows installer does not include it.
"""
