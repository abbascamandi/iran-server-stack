# Xray integration with Aether

The generator creates one SOCKS outbound per Aether instance:

```bash
python3 scripts/xray.py
```

Output: `.generated/xray-outbounds.json`.

This JSON is a **fragment**, not a complete Xray configuration and not a replacement for the panel's generated configuration. Review it, then merge its `outbounds` entries into the Xray configuration managed by 3x-ui. Keep all existing inbounds, API settings, routing, DNS and other outbounds intact.

The generated servers use `127.0.0.1:<host_port>` because 3x-ui/Xray uses host networking in this stack and each Aether host port is published only on loopback.

## Optional user-specific routing

`routing-rule.example.json` is only a template. Replace `REPLACE_WITH_CLIENT_EMAIL` with an actual Xray client email from the panel, and insert the rule before any catch-all rule. For example, this sends that matching client through `aether-psiphon`. Do not commit real client emails or user exports.

After changing Xray settings, use the panel's configuration test/apply controls and verify a test client before relying on the route. The generator never changes the 3x-ui database or restarts Xray.
