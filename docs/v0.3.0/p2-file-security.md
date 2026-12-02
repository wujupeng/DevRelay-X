# P2 File Security

## Security boundary

All project filesystem operations are implemented in the Rust Tauri host's
`ProjectService`. The renderer does not receive arbitrary filesystem,
process, or shell access. A user selects a root through the native folder
picker; commands subsequently accept a registered project ID and a relative
path. The service opens a capability-rooted directory and resolves each
relative component beneath that root.

The service validates relative paths and names, protects `.git`, rejects
observed symlinks, and does not recursively delete directories. Non-empty
directories cannot be deleted. File reads and writes are limited to 1 MiB;
directory listings and Git output are bounded. Binary and invalid UTF-8 files
are rejected by the text editor. Git is invoked through fixed read-only
commands with inherited `GIT_*` variables removed and fsmonitor disabled.

## Save and conflict handling

Each file read returns a SHA-256 digest and UTF-8 BOM/line-ending metadata.
Save requires the digest from the last read; if the on-disk content changed,
the service returns a conflict rather than silently overwriting it. The
service preserves the recorded BOM and CRLF/LF form, writes the requested
content, and reads it back for verification. The UI also polls open files and
marks a tab externally changed when its digest differs.

This is optimistic conflict detection, not an operating-system atomic
compare-and-swap. A narrow race between the final check and replacement is
not certified. Windows junction/reparse-point behavior has not been
independently validated and must not be described as fully protected.

## Secret and exclusion policy

The project owner may open any supported in-root text file. There is no
separate denylist for names such as `.env`, and this feature does not identify
or redact secret values. Users must not treat a project root as a secret
boundary or include secret file contents in screenshots, logs, or evidence.
Ignored-directory settings only control tree/search visibility; they do not
grant access outside the registered root. `.git` remains protected regardless
of the configurable ignore list.

## Automated security coverage

`project_service.rs` includes tests for:

- Traversal, absolute, UNC, and invalid path/name rejection.
- Symlink escape and symlinked-directory refusal where the platform permits
  symlink creation.
- Non-recursive directory deletion.
- Binary and oversized file rejection.
- External edits causing a save conflict.
- `.git` protection and configurable directory exclusions.
- Root-scoped create, rename, delete, read, and real Git diff behavior.

The tests do not certify every Windows reparse-point type, hard-link behavior,
or the concurrent replacement race. Those remain platform-specific validation
gaps.
