"""Interactive login using exactly the same persistent Chromium profile."""
from watcher import entry

if __name__ == "__main__":
    raise SystemExit(entry(manual=True))
