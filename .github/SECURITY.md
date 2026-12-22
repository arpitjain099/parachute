# Security Policy

## Reporting a vulnerability

Please report security issues privately through GitHub's private vulnerability
reporting: open the repository's **Security** tab and choose **Report a
vulnerability**. This creates a private advisory that only the maintainers can
see.

Please do not open a public issue for a security problem.

When you report, it helps to include:

- a description of the issue and its impact,
- the steps or a proof of concept to reproduce it,
- the version or commit you tested,
- any suggested fix, if you have one.

## Scope

Parachute runs locally on your machine and, in its default configuration, does
not send your data off the device. The areas most worth scrutiny are the action
safety gate (which asks before risky actions), the local HTTP server, and the
handling of any model endpoint you configure.

## Supported versions

This is an early-stage project under active development. Fixes land on the
default branch, so please test against the latest commit before reporting.

## Response

Reports are reviewed on a best-effort basis. Thank you for helping keep the
project and its users safe.
