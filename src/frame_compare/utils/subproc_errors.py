"""Cleanup errors shared by the process launcher and platform handles."""


class SubprocessCleanupError(Exception):
    """An owned child, process tree, pipe, or handle could not be released."""
