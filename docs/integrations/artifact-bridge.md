# Artifact Bridge Integration (`ueab 0.8.0`)

- **Contract**: `ueso.interop.artifact_bridge` (`1.0.0`) — `ArtifactExchangeReceipt`.
- **Status**: **IMPLEMENTED AND TESTED** against live `ueab.contracts.Checksum` (`ueab 0.8.0`, zero external deps) in `tests/test_integrations_v31.py`.
- **Integrity**: Re-hashes files on disk, rejects missing files and SHA-256 mismatches (`ArtifactError`), and preserves run/attempt association.
