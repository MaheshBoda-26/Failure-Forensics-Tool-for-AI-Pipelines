# Deployment lessons

- Verify workspace billing eligibility before selecting a paid Render plan. For a free demo, seed traces at startup and document the ephemeral storage.

- When enabling frontend tests in CI, check the locked test dependencies’ Node.js requirements and use the same runtime locally and in CI.

- For demo screens, keep only action labels, results, and evidence visible by default. Put sample text, raw payloads, and supporting checks behind controls.

- Before an authenticated smoke test, verify the credential's provider and configured destination together. Never change the destination while reusing an unverified credential from a compatibility variable.
