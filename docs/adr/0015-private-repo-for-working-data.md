# ADR-015: Keep weekly working data in a private companion repo

- **Status:** Proposed
- **Date:** 2026-12-31

## Decision

The weekly run keeps its working data in a second, private GitHub repo. It holds only:

| Folder | Content |
|---|---|
| `store/` | `fetch.json` and the last good text of each page (#7) |
| `extracted/` | The last good extracted JSON of each state, with the `sha256` of every page text it was made from (#10, #11) |

- **Start:** the run copies both folders in. If `store/` is missing or anything is damaged, it stops. Only an explicit first-run option may start without `store/`, and it refuses to run when either folder holds data. A state without extracted JSON is one that has not been extracted yet, not damage.
- **Save:** one commit after the fetch and one after the extraction, even when the quality gate later blocks publishing. Paid model calls are then never repeated because of a blocked release.
- **Good data stays:** a failed, rejected or empty extraction never replaces a state's last good JSON. The state is marked failed, and the build uses the kept JSON.
- **Interrupted run:** a state whose fetch succeeded is extracted again whenever its page hashes differ from those in its JSON, not only when a page changed this week. A run that stops between the two commits is therefore completed by the next successful one. A state whose fetch failed is not extracted: it keeps its JSON and is marked failed (F6).
- **Access:** the workflow uses a deploy key with write access to that repo only, stored as a secret in this repo. The operator is the only person with access to the private repo and its history. Anyone else needs the operator's approval.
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
| GitHub Actions cache | [Removed after more than 7 days without use](https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching), so one late or skipped weekly run can lose everything. Anyone who can open a pull request can read it. |
| Workflow artifacts | Reading them needs only [read access to the repo](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts), which is public. In a public repo they last at most 90 days. |
| A branch in this repo | Publishes the page text. |
| Encrypted files in this repo | A leaked key would expose every past version for good. |
| Keep only hashes and extracted JSON, in public | Needs no second repo. But a page that fails could not be read again after a prompt or model change, and extracted JSON would be public before the gate checks it. |
| A storage service or database | Another account, and usually a cost. |
