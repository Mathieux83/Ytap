from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("ytap")
except PackageNotFoundError:  # running from a bare source tree
    __version__ = "0+unknown"
