# Priority model pools

Open **Settings > Providers > Model Pools** to create a named, ordered list of
models. Members can use different configured providers or accounts, including
manually entered model identifiers. Select a pool in chat or agent settings,
or use **Set Default** on the pool page.

A pool named `small` uses `provider: "@pool"` and `model: "small"` in chat
requests and agent cards. The global default is `llm.default_model: "@pool/small"`.
Pool names are immutable lowercase identifiers of up to 64 characters, using
letters, numbers, underscores and hyphens. Nested pools and duplicate members
are rejected. Pools support automatic reasoning effort only.

## Priority and recovery

Each model call starts with the first available member. Rate limits, connection
errors, timeouts and server errors allow two retries per member by default. Full
jitter samples a delay between zero and the capped exponential backoff, whose
first two upper bounds are one and two seconds by default. Authentication
failures, missing models and exhausted credit or quota switch immediately to the
next member. Invalid requests, content-policy failures, application errors and
cancellation stop the call without switching.

The pool shares a 25-second retry budget by default, including time spent in
attempts and backoff. If a retry wait would use up the budget, the pool moves to
the next available member while time remains. Calls already underway can finish
after the budget expires. A failure after expiry ends the pool call.

Failed members are skipped for 60 seconds by default, or one hour when credit
or quota is exhausted. Provider retry/reset information takes precedence for
the cooldown. A retryable rate limit waits at least as long as the provider
requests, with up to 250 ms of extra jitter within the cap and remaining budget.
Provider waits above the cap skip the retry. After the cooldown expires, the
next request can probe the preferred member again. Each member allows one
recovery probe at a time.

If output has started, including reasoning or tool-call output, the call stops
on error without retrying or switching models. Previously completed tool steps
are not replayed. Usage records identify the actual provider and model and
include the logical `pool_name` in usage metadata.

When switching from Gemini to Gemma, the Google adapter removes thought signatures
from the outgoing Gemma request. Gemma rejects Gemini signatures in replayed tool
calls and text. Stored history retains the signatures for subsequent Gemini calls.

Configuration persists in the existing `runtime_settings` table at
`llm.model_pools.<name>`. Cooldowns are process-local RAM state: they survive
across conversations while the application runs, and reset on restart. No
background health checks, balance polling or cross-process synchronization run.
Use **Reset State** after repairing a connection to bypass its cooldown.

## Management API

All routes require the same admin authentication and CSRF protections as other
dashboard management routes.

| Method | Route | Purpose |
| --- | --- | --- |
| GET | `/dashboard-api/model-pools` | List configurations and current member availability |
| POST | `/dashboard-api/model-pools` | Create a pool |
| PUT | `/dashboard-api/model-pools/{name}` | Replace members and retry settings |
| DELETE | `/dashboard-api/model-pools/{name}` | Delete an unreferenced pool |
| POST | `/dashboard-api/model-pools/{name}/reset` | Clear temporary availability state |

Example creation body:

```json
{
  "name": "small",
  "members": [
    {"provider": "primary", "model": "fast-model"},
    {"provider": "backup", "model": "another-model"}
  ],
  "retry_count": 2,
  "retry_base_delay_seconds": 1.0,
  "retry_max_delay_seconds": 10.0,
  "retry_backoff_multiplier": 2.0,
  "retry_deadline_seconds": 25.0,
  "cooldown_seconds": 60,
  "quota_cooldown_seconds": 3600
}
```

Updates use the same body without `name`. Retry count accepts integers from
zero to five. Retry timing fields are optional. Values in seconds must be
positive and finite, and the multiplier must be finite and at least one.
Existing pools and new pools use the defaults shown above for absent timing
fields. An update preserves the stored value for any omitted timing field.
Recovery delays must be positive integers. References from agents or the global
default prevent pool deletion. Pool membership prevents provider deletion. Pools
skip disabled providers. Edit pool definitions through the pool management API.

Custom provider factories must honor `ModelConfig.disable_retries`, disabling
both SDK retries and any adapter-specific retry loop. The main chat LLM node
also uses application-level retries for direct models. It can retry the same
model twice on a transient error before content, reasoning or tool-call output
has started. It uses the default backoff, jitter and retry budget shown above.
Other direct model clients use the adapter's retry policy. Internal provider
extensions are optional and maintained separately from the core repository.

When no member is available, calls fail with `model_pool_exhausted` and the
earliest known recovery time. Pools use their explicit member list as the whole
fallback chain; the legacy global fallback still applies to direct model
selection.
