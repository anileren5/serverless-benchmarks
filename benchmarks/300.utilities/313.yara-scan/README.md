# 313.yara-scan - YARA Scanning

**Type:** Utilities
**Languages:** Python
**Architecture:** x64

## Description

The benchmark downloads synthetic binary files from object storage, computes their
SHA-256 hashes, and scans them sequentially using YARA. It uploads a JSON report
containing file identities and matched rules, and returns its storage location
and phase measurements.

See [WORKLOAD.md](WORKLOAD.md) for profiles, configuration, validation and tests.
