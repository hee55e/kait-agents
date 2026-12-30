"""
Tools package.

This file exists to make `tools.*` a regular Python package.
PyInstaller's module discovery is more reliable with explicit packages
than with namespace packages when dynamic imports (e.g., UTCP handlers)
are used.
"""
