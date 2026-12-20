# qwed-verification vectors

Copies, unchanged, of files from QWED-AI/qwed-verification at commit
`d9038043129ef4a18c18933664fcd1cb7460ac2e`:

| Here | There |
|------|-------|
| `canonical-json.json` | `sdk-fixtures/encoding/canonical-json.json` |
| `verification-context.json` | `sdk-fixtures/documents/verification-context.json` |
| `verification-context-1.0.schema.json` | `spec/v1.0/schemas/verification-context.schema.json` |

The Python tests (`tests/test_canonical_json.py`, `tests/test_verification_context.py`)
and the Express tests (`middleware/express/test-context.js`) read them, as the
QWED server and SDKs do. Do not edit them here: copy them again from
qwed-verification and update the commit above.
