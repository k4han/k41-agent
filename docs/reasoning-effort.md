# Model-specific reasoning effort

The chat dashboard reads supported effort levels and documented defaults from
the installed LangChain partner packages. Selecting a different model resets
effort to that model's default, or the agent card's effort for its configured
model. Selecting Auto bypasses the agent card default and uses the model's
default. If its default is unknown, Auto leaves the choice to the provider.
If model resolution uses the configured fallback, the fallback model's default
replaces the requested model's effort override. Invalid effort overrides for
the directly requested model are still rejected.

The model catalog API exposes `reasoning_effort_levels` and
`reasoning_effort_default`. A null levels value means metadata is missing; an
empty array means configurable effort is unavailable. The dashboard disables
the control in either case. Reasoning support alone does not establish which
effort levels are accepted. Gemini 2.5 uses a token budget instead of effort
levels and is not offered a categorical effort selector.

## Agent card defaults

Agent Markdown frontmatter accepts a model ID string or structured model settings:

```yaml
provider: anthropic
model:
  id: claude-opus-5-5
  effort: low
```

The parser keeps the model ID in `model` and exposes the optional effort as
`reasoning_effort` in agent configuration and dashboard responses. Saving a card
with an effort writes the structured YAML form; existing string model settings
remain supported. The agent editor preserves and can edit this default.
If both `model.effort` and the flat `reasoning_effort` field are supplied, their
values must match; conflicting values are rejected.

An explicit per-run `reasoning_effort` takes precedence over the card default.
The value `auto` explicitly selects the model default; omitting the field
inherits the applicable agent card default. `auto` is not sent to the provider
as an effort level.
The card default applies only to its configured model and provider. Choosing a
different model or resolving a fallback uses that model's default instead.
When a saved card level is removed from the model's supported list, subsequent
runs use the model default.
Empty or `default` providers and empty, `default`, or legacy `provider default`
models are resolved to their configured identities before matching the card.
The chat effort selector starts with the selected agent's default when available.
Effort validation and missing metadata follow the same provider rules described
below.

## Configuring a model

Open **Settings → Providers**, edit the connection, and go to **Models → Model
Settings**. Choose a model ID or enter the exact ID and select **Edit model**.

- Set **Max context (tokens)** to override the model's context limit in chat
  and in context management. Clear the field to use the catalog or installed
  profile limit. The automatic fallback is 128,000 tokens.
- Enable **Customize thinking levels** and check the levels the model accepts.
  Use **Add level** for a provider-specific code. The code is also the value
  sent to the provider. Clear all checks to disable the effort selector, or
  turn off customization to use the detected list again.
- Use **Default thinking level** to inherit the detected default, choose the
  provider default, or select a checked level. Select **Save changes** to
  apply the model settings.

The editor loads existing settings from
`llm.providers.<provider>.model_profiles`. The settings API accepts an object
or a JSON string keyed by model ID. Each entry may specify `context_window`,
`reasoning_effort_levels`, and `reasoning_effort_default`. Context must be a
positive whole number and level codes must be unique lowercase identifiers.
When both a level list and a named default are supplied, the default must be
in the list. Models named in the overrides are included in the selectable
model list.

Overrides affect both discovery and runtime requests. OpenAI, Anthropic, and
Gemini 3+ receive LangChain's standard `reasoning_effort` parameter. GPT-6
uses the Responses API even without effort metadata, including namespaced model
IDs such as `openai/gpt-6.1-sol`. Its effort overrides use `reasoning.effort`. Custom
OpenAI-compatible endpoints must support the corresponding OpenAI request
format; declaring metadata does not change an endpoint's API capabilities.

Metadata comes from installed package registries, not a live provider
capabilities query. Update the partner packages when model metadata changes,
or supplement the missing information through the provider setting.
