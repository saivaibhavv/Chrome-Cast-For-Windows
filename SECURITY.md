# Security Policy

## Supported versions

Security fixes are made for the latest release. Please update before reporting.

## Reporting a vulnerability

**Please don't open a public issue for security problems.**

Report privately through GitHub:
[**Security → Report a vulnerability**](https://github.com/saivaibhavv/Chrome-Cast-For-Windows/security/advisories/new).

Include what you found, how to reproduce it, and the impact you think it has. You can expect an
acknowledgement within a few days. We'll keep you updated and credit you in the release notes if you wish.

## Scope notes

- The app only talks to devices on your local network: Google Cast devices (TLS control channel,
  port 8009) and the encrypted RTP audio stream (AES-128-CTR with a per-session random key).
- It does not run a server or open inbound ports beyond replies to its own UDP stream and mDNS discovery.
- Release binaries are built from this repository by GitHub Actions; compare against `SHA256SUMS.txt`.
