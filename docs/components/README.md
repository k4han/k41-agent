# Component gallery

Run the internal catalog from the repository root with Node.js 22 or newer and pnpm.

```sh
pnpm install
pnpm components:dev
```

Open <http://127.0.0.1:5175/docs/components/>. The gallery uses local sample data and does not require the dashboard server. Its build is separate from the public VitePress site and the dashboard.

```sh
pnpm components:check
pnpm components:build
pnpm components:preview
```

The static build is written to `dist/components/`. The preview server serves it at <http://127.0.0.1:4175/docs/components/>.

## Add an example

1. Add `examples/<group>/<ComponentName>.tsx` under one of the existing groups.
2. Import the component by name from `@/components/...` and export a default Solid component that renders it with sample data. Use the example's JSDoc comment for the description.
3. Run `pnpm components:check` and open the example in the gallery.

The gallery shows the example file as its code sample and reads props, types, and required flags from the imported component's TypeScript signature. Include providers or route styles in the example when the component needs them.
