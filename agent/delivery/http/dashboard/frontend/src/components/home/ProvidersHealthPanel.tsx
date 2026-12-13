import { For, Match, Show, Switch } from "solid-js";
import { Cpu } from "lucide-solid";

import { Button } from "@/components/Button";
import { EmptyState } from "@/components/EmptyState";
import { StatusBadge } from "@/components/StatusBadge";
import { truncateText } from "@/lib/utils";
import type { ProviderHealth } from "@/types";

export function ProvidersHealthPanel(props: { providers: ProviderHealth[] }) {
  return (
    <section class="panel">
      <div class="panel-header split">
        <div>
          <div class="panel-title">LLM providers</div>
          <div class="panel-subtitle">
            Configured providers and their default model.
          </div>
        </div>
        <Button size="sm" href="/settings/providers">
          Manage
        </Button>
      </div>
      <div class="panel-body">
        <Show
          when={props.providers.length > 0}
          fallback={
            <EmptyState
              icon={<Cpu size={20} />}
              message="No LLM providers configured."
              hint="Add a provider with an API key to start using agents."
              href="/settings/providers"
              action="Add provider"
            />
          }
        >
          <ul class="provider-list">
            <For each={props.providers}>
              {(provider) => (
                <li class="provider-row">
                  <div class="provider-row-main">
                    <div class="provider-row-name">
                      <span>{provider.name}</span>
                      <span class="muted provider-row-type">{provider.type || "—"}</span>
                    </div>
                    <div class="muted provider-row-meta">
                      {provider.default_model
                        ? truncateText(provider.default_model, 48)
                        : "No default model"}
                    </div>
                  </div>
                  <ProviderStatus provider={provider} />
                </li>
              )}
            </For>
          </ul>
        </Show>
      </div>
    </section>
  );
}

function ProviderStatus(props: { provider: ProviderHealth }) {
  return (
    <Switch fallback={<StatusBadge status="incomplete" variant="warning">Setup incomplete</StatusBadge>}>
      <Match when={props.provider.ready}>
        <StatusBadge status="ready" variant="success">Ready</StatusBadge>
      </Match>
      <Match when={!props.provider.enabled}>
        <StatusBadge status="disabled">Disabled</StatusBadge>
      </Match>
      <Match when={!props.provider.has_api_key}>
        <StatusBadge status="missing_api_key" variant="warning">No API key</StatusBadge>
      </Match>
    </Switch>
  );
}
