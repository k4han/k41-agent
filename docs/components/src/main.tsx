import { ChevronRight, Code2, ExternalLink, Layers3, Menu, Moon, RotateCcw, Search, Sun, X } from "lucide-solid";
import { createEffect, createSignal, For, lazy, onCleanup, onMount, Show, Suspense, type Component } from "solid-js";
import { Dynamic, render } from "solid-js/web";
import { components, type ComponentEntry, type Prop } from "virtual:component-gallery";

import { CopyButton } from "@/components/CopyButton";
import { ToastProvider } from "@/components/Toast";
import "@/styles.css";
import logo from "../../../website/assets/favicon.svg";
import "./gallery.css";

const examples = import.meta.glob<{ default: Component }>("../examples/*/*.tsx");
const snippets = import.meta.glob<string>("../examples/*/*.tsx", { query: "?raw", import: "default", eager: true });
const previews = Object.fromEntries(Object.entries(examples).map(([path, load]) => [path, lazy(load)]));
const groups = [
  { id: "actions", name: "Actions" },
  { id: "inputs", name: "Inputs" },
  { id: "form-layout", name: "Form layout" },
  { id: "feedback", name: "Feedback" },
  { id: "overlays", name: "Overlays" },
  { id: "data-display", name: "Data display" },
];
const themeKey = "k41-component-gallery-theme";
const sourceRoot = "https://github.com/k4han/k41-agent/blob/main/";

function componentFromHash() {
  const name = window.location.hash.slice(1).toLowerCase();
  return components.find((entry) => entry.name.toLowerCase() === name)
    ?? components.find((entry) => entry.name === "Button")
    ?? components[0];
}

function PropsTable(props: { rows: Prop[]; label: string }) {
  return (
    <div class="props-scroll">
      <table class="props-table" aria-label={props.label}>
        <thead><tr><th scope="col">Prop</th><th scope="col">Type</th><th scope="col">Required</th></tr></thead>
        <tbody>
          <For each={props.rows}>
            {(row) => (
              <tr>
                <th scope="row">
                  <code>{row.name}</code>
                  <Show when={row.description}><span class="prop-description">{row.description}</span></Show>
                </th>
                <td>
                  <code>{row.type}</code>
                  <Show when={row.values}><code class="prop-description">{row.values}</code></Show>
                </td>
                <td>{row.required ? <span class="required-label">Yes</span> : "No"}</td>
              </tr>
            )}
          </For>
        </tbody>
      </table>
    </div>
  );
}

function ComponentPage(props: { entry: ComponentEntry }) {
  const [showCode, setShowCode] = createSignal(false);
  const [previewVersion, setPreviewVersion] = createSignal(1);
  const entry = () => props.entry;
  const declared = () => entry().props.filter((prop) => !prop.inherited);
  const inherited = () => entry().props.filter((prop) => prop.inherited);
  const snippet = () => snippets[entry().example].trim();

  return (
    <>
      <header class="component-heading">
        <div class="component-path">
          <span>Components</span><ChevronRight size={13} />
          <span>{groups.find((group) => group.id === entry().group)?.name}</span>
        </div>
        <div class="component-title-row">
          <h2>{entry().name}</h2>
          <a class="source-link" href={sourceRoot + entry().source} target="_blank" rel="noreferrer">
            View source <ExternalLink size={13} aria-hidden="true" />
          </a>
        </div>
        <p>{entry().description}</p>
      </header>

      <section class="preview-card" aria-labelledby="preview-title">
        <div class="preview-toolbar">
          <h3 id="preview-title"><Layers3 size={16} aria-hidden="true" /> Preview</h3>
          <div class="preview-actions">
            <button type="button" class="gallery-icon-button" title="Reset preview" aria-label="Reset preview"
              onClick={() => setPreviewVersion((value) => value + 1)}>
              <RotateCcw size={15} />
            </button>
            <button type="button" class="code-toggle" aria-expanded={showCode()} aria-controls="example-code"
              onClick={() => setShowCode(!showCode())}>
              <Code2 size={15} aria-hidden="true" /> {showCode() ? "Hide code" : "Show code"}
            </button>
          </div>
        </div>
        <div class="preview-stage" data-group={entry().group}>
          <Show when={previewVersion()} keyed>
            {(version) => (
              <div class="example" data-preview-version={version}>
                <Suspense fallback={<span role="status">Loading example…</span>}>
                  <Dynamic component={previews[entry().example]} />
                </Suspense>
              </div>
            )}
          </Show>
        </div>
        <div id="example-code" class="example-code" hidden={!showCode()}>
          <Show when={showCode()}>
            <div class="code-toolbar">
              <span>{entry().name}.tsx</span>
              <CopyButton value={snippet} size="sm" variant="ghost" ariaLabel="Copy example code"
                successMessage="Example code copied" showIcon>
                Copy
              </CopyButton>
            </div>
            <pre tabindex="0" aria-label="Example source code"><code>{snippet()}</code></pre>
          </Show>
        </div>
      </section>

      <section class="api-section" aria-labelledby="api-title">
        <h3 id="api-title">Props API</h3>
        <p class="api-intro">Types and required props from the component’s TypeScript signature.</p>
        <Show when={declared().length} fallback={<p class="no-props">This component takes no props.</p>}>
          <PropsTable rows={declared()} label={`${entry().name} props`} />
        </Show>
        <Show when={inherited().length}>
          <details class="inherited-props">
            <summary>Inherited HTML attributes ({inherited().length})</summary>
            <PropsTable rows={inherited()} label={`${entry().name} inherited HTML attributes`} />
          </details>
        </Show>
      </section>
    </>
  );
}

function Gallery() {
  const [selected, setSelected] = createSignal(componentFromHash());
  const [query, setQuery] = createSignal("");
  const [showNav, setShowNav] = createSignal(false);
  const [dark, setDark] = createSignal(
    (localStorage.getItem(themeKey) ?? (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")) === "dark",
  );
  let main: HTMLElement | undefined;

  const visibleGroups = () => {
    const search = query().trim().toLowerCase();
    return groups.map((group) => ({
      ...group,
      items: components.filter((entry) => entry.group === group.id
        && `${entry.name} ${entry.description} ${group.name}`.toLowerCase().includes(search)),
    })).filter((group) => group.items.length);
  };

  createEffect(() => document.documentElement.classList.toggle("dark", dark()));
  onMount(() => {
    const onHashChange = () => {
      setSelected(componentFromHash());
      window.scrollTo(0, 0);
    };
    window.addEventListener("hashchange", onHashChange);
    onCleanup(() => window.removeEventListener("hashchange", onHashChange));
  });

  return (
    <ToastProvider>
      <a class="skip-link" href="#gallery-content" onClick={(event) => { event.preventDefault(); main?.focus(); }}>
        Skip to component
      </a>
      <header class="gallery-header">
        <div class="gallery-brand">
          <img src={logo} width="36" height="36" alt="" />
          <span>K41 Agent</span>
        </div>
        <div class="gallery-header-actions">
          <button type="button" class="gallery-icon-button mobile-menu" aria-label="Browse components"
            aria-expanded={showNav()} aria-controls="component-navigation" onClick={() => setShowNav(!showNav())}>
            <Show when={showNav()} fallback={<Menu size={20} />}><X size={20} /></Show>
          </button>
          <button type="button" class="gallery-icon-button" title={dark() ? "Use light theme" : "Use dark theme"}
            aria-label={dark() ? "Use light theme" : "Use dark theme"} onClick={() => {
              const next = !dark();
              setDark(next);
              localStorage.setItem(themeKey, next ? "dark" : "light");
            }}>
            <Show when={dark()} fallback={<Moon size={17} />}><Sun size={18} /></Show>
          </button>
        </div>
      </header>
      <div class="gallery-layout">
        <aside class="gallery-sidebar" data-open={showNav()} id="component-navigation">
          <label class="component-search">
            <Search size={17} aria-hidden="true" />
            <input type="search" aria-label="Search components" placeholder="Search components…" value={query()}
              onInput={(event) => setQuery(event.currentTarget.value)} />
          </label>
          <nav aria-label="Components">
            <Show when={visibleGroups().length} fallback={<p class="empty-search" role="status">No matching components.</p>}>
              <For each={visibleGroups()}>
                {(group) => (
                  <section class="nav-group">
                    <h2>{group.name}</h2>
                    <ul>
                      <For each={group.items}>
                        {(entry) => (
                          <li>
                            <a href={`#${entry.name.toLowerCase()}`}
                              aria-current={selected() === entry ? "page" : undefined}
                              onClick={(event) => {
                                if (!event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey && showNav()) {
                                  setShowNav(false);
                                  main?.focus({ preventScroll: true });
                                }
                              }}>
                              {entry.name}
                            </a>
                          </li>
                        )}
                      </For>
                    </ul>
                  </section>
                )}
              </For>
            </Show>
          </nav>
        </aside>
        <main class="gallery-content" id="gallery-content" ref={main} tabindex="-1">
          <div class="gallery-intro">
            <h1>Component gallery</h1>
            <p>Live examples and props for the shared dashboard components.</p>
          </div>
          <Show when={selected()} keyed>
            {(entry) => <ComponentPage entry={entry} />}
          </Show>
        </main>
      </div>
    </ToastProvider>
  );
}

render(() => <Gallery />, document.getElementById("gallery")!);
