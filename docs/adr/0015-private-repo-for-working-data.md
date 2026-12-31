# ADR-015: Keep weekly working data in a private companion repo

- **Status:** Proposed
- **Date:** 2026-12-31

## Decision

The weekly run keeps its working data in a second, private GitHub repo. It holds only:

| Folder | Content |
|---|---|
| `store/` | `fetch.json` and the last good text of each page (#7) |
| `extracted/` | The last extracted JSON of each state (#10, #11) |

- **Start:** the run copies both folders in. If they are missing or damaged, it stops. Only an explicit first-run option may start without them.
- **Save:** one commit after the fetch and one after the extraction, even when the quality gate later blocks publishing. Paid model calls are then never repeated because of a blocked release.
- **Access:** a deploy key with write access to that repo only, stored as a secret in this repo.
- **Last release:** read from this repo's published files, never from the private one. A blocked release therefore never becomes the baseline for IDs and changes.

## Why

- GitHub's runners start empty, but a failed page needs last week's text and a failed state needs last week's rows (F6).
- Page text can hold staff names and personal emails. This repo is public, so the text cannot be kept in it.
- Git gives a history: a bad week can be undone, and every release's inputs can be found again.
- It costs nothing and needs no server.

## Trade-off

- The operator creates the repo and the key once. A deploy key has no expiry date, so it must be replaced by hand if it leaks.
- Someone who copies the project needs their own private repo, or starts with a first run.
- The private repo keeps old page text in its history until someone deletes it.

## Turned down

| Option | Why not |
|---|---|
| GitHub Actions cache | [Removed after 7 days without use](https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching), and we run every 7 days. Anyone who can open a pull request can read it. |
| Workflow artifacts | Reading them needs only [read access to the repo](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts), which is public. In a public repo they last at most 90 days. |
| A branch in this repo | Publishes the page text. |
| Encrypted files in this repo | A leaked key would expose every past version for good. |
| Keep only hashes and extracted JSON, in public | Needs no second repo. But a page that fails could not be read again after a prompt or model change, and extracted JSON would be public before the gate checks it. |
| A storage service or database | Another account, and usually a cost. |
