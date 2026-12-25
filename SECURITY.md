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

## Reporting a vulnerability

Please report privately through GitHub's private vulnerability
reporting: the **Security** tab of this repository, then **Report a
vulnerability**. Do not open a public issue with the details. If that
option is unavailable, open a public issue that only asks for a
private channel, without any details of the flaw.

Include the smallest input that reproduces the problem and what you
expected instead. There is no bounty program.
