# Security policy

## Supported versions

Only the latest release is supported.

RepoFresco is zero-dependency and makes no network calls: it reads a
local repository with read-only git queries, scrubs `GIT_*`
environment variables, disables lazy fetching (a partial clone errors
instead of fetching), pins git settings that could run commands or
change numbers, and never modifies the repository's history or
working tree. It writes only the output file named with `-o`,
overwriting it if it exists. A crafted repository (author
names, filenames, timestamps) that crashes it, hangs it, or injects
markup/script into the generated SVG is a security bug, not just a
bug — posters get embedded in READMEs and web pages.

## Threat model

Trusted: the user's own global/system git configuration (including
`safe.directory` exceptions), the `git` binary, and the Python
interpreter. Untrusted: the repository being painted — its history,
author names, filenames, timestamps, `.git/config`, attributes, and
mailmap — and the caller's `GIT_*` environment. RepoFresco scrubs
`GIT_*`, disables lazy fetching and grafts/replace refs, and pins
the git settings that could run commands or change numbers; a
crafted repository must not execute code, use the network, corrupt
the poster, or silently change the numbers beyond the documented
counting rules and warnings. The only file written is the named
output (atomically replaced); no data is collected or uploaded, so
there is nothing to delete beyond the poster itself.

## Reporting a vulnerability

Please report privately through GitHub's private vulnerability
reporting: the **Security** tab of this repository, then **Report a
vulnerability**. Do not open a public issue with the details. If that
option is unavailable, open a public issue that only asks for a
private channel, without any details of the flaw.

Include the smallest input that reproduces the problem and what you
expected instead. There is no bounty program.
