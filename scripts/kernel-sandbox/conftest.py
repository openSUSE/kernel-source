try:
    import kernel_sandbox  # noqa: F401  # exits on an unsupported python, see kernel_sandbox.MIN_PYTHON
except SystemExit:
    collect_ignore_glob = ["tests/*"]
