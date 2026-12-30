# ADR-004: Publish from a fresh repo, not by making the earlier private one public

- **Status:** Accepted
- **Date:** 2026-12-15

## Why

The earlier repo's git history contains contact details and notes that must not be published. Deleting a file does not remove it from history.

## Trade-off

The public repo starts without the earlier commit history. The private repo stays as the archive.

## Turned down

- Rewriting history with `git filter-repo`: easy to miss something, and earlier clones keep the old history.
