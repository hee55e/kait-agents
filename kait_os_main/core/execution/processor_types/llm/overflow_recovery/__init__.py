"""Overflow recovery strategy helpers for the LLM processor runtime.

The execution pipeline owns provider-call orchestration and retry flow; modules in
this package own mode-specific policy/adapter seams that should not bloat the
pipeline itself.
"""
