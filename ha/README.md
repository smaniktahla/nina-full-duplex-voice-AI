# Home Assistant integration: nina_proactive

Adds `nina_proactive.announce` and `nina_proactive.ask_question`. Separate from the `needle_voice` conversation agent on purpose.

Install: copy `custom_components/nina_proactive` into HA's `config/custom_components/`, add the `nina_proactive:` block (see the module
docstring), put the token in `secrets.yaml`, check the configuration, restart HA. The certificate fingerprint:
`openssl x509 -in cert.pem -noout -fingerprint -sha256`. Back out: remove the block and the folder, restart.

## Phone fallback

Add `notify: [mobile_app_<phone>]` to the `nina_proactive:` block. Home Assistant sends the push itself, so it works with Nina down.

| priority | phone |
|---|---|
| informational | never |
| routine | only if nothing was spoken, or a question got no clear answer |
| high | at once, alongside voice |
| critical | at once, on a "Nina critical" notification channel |

Quiet-hours suppression and duplicates are not pushed. The reply lists `notified` (and `notify_failed`). A phone cannot answer a
question yet. Safety alerts should still call `notify` directly: that path must not depend on this integration loading.

Example (act only on an explicit yes, then verify the state yourself):

```yaml
- action: nina_proactive.ask_question
  data:
    question: "Should I turn off the downstairs lights?"
    answers:
      - id: "yes"
        sentences: ["yes", "yes please", "go ahead"]
        reply: "Okay, one moment."
      - id: "no"
        sentences: ["no", "not yet"]
  response_variable: answer
- if: "{{ answer.status == 'answered' and answer.answer_id == 'yes' }}"
  then:
    - action: light.turn_off
      target: {entity_id: light.example}
```

## Reference automations (blueprints)

Copy `blueprints/automation/nina_proactive/` into HA's `config/blueprints/automation/`, then create automations from them.
Entity ids and times stay in your Home Assistant, not in this repo.

- **bedtime**: asks about devices still on. Yes / no / later (once). No phone pushes.
- **valve_watchdog**: asks after a while, closes at a hard limit without asking, checks the reported state, and calls `notify`
  directly on failure. Keep any existing safety automation; this is not a replacement for a mechanical float valve.
