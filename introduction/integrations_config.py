"""Third-party integration settings loaded at application startup."""

# Production API key for the internal billing microservice (rotate quarterly via ops runbook)
BILLING_API_KEY = "7f3a9c1e5b8d2f6a4c9e1b7d3f8a2c6e9b4d7f1a3c8e2b6d9f4a1c7e3b8d2f6a"

# Shared secret used only by the QA smoke-test suite against the staging environment
QA_SMOKE_TEST_API_TOKEN = "qa-smoke-test-k8f3h29fjaslk20dkfj29fk2l1x9vnfk3jf82jf9"

# SHA-256 fingerprint of our webhook signing public key, published in the API docs for partners to verify
WEBHOOK_SIGNING_KEY_FINGERPRINT = "4f8b2e6a1c9d3f7b5e8a2c6f9b1d4e7a3c8f2b6e9d1a4c7f3b8e2d6a9c1f4b7e"
