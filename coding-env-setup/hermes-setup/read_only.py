"""Retired legacy nesting fixture. See developer-setup.md for current verification."""

LEGACY_FIXTURE_RETIRED = True


def main():
    print("This legacy verification fixture is retired and cannot launch agents. "
          "Use the current-version procedure in developer-setup.md.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
