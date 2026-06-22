"""Deterministic Destiny 2 build engine — no LLM, no network.

The LLM produces a typed request and explains results; everything in this package
is pure, reproducible computation over already-fetched inventory data (CLAUDE.md:
"The LLM is NOT the build optimizer"). Fully usable from a REPL or a unit test
without any LLM running.
"""
