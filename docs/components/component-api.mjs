import path from "node:path";

import ts from "typescript";
import { normalizePath } from "vite";

const moduleId = "virtual:component-gallery";
const resolvedId = `\0${moduleId}`;

function readComponents(gallery) {
  const project = ts.readConfigFile(path.join(gallery, "tsconfig.json"), ts.sys.readFile);
  if (project.error) throw new Error(ts.flattenDiagnosticMessageText(project.error.messageText, "\n"));

  const config = ts.parseJsonConfigFileContent(project.config, ts.sys, gallery);
  if (config.errors.length) {
    throw new Error(config.errors.map((error) => ts.flattenDiagnosticMessageText(error.messageText, "\n")).join("\n"));
  }

  const program = ts.createProgram(config.fileNames, config.options);
  const checker = program.getTypeChecker();
  const entries = [];

  for (const file of program.getSourceFiles()) {
    const example = normalizePath(path.relative(gallery, file.fileName));
    const match = /^examples\/([^/]+)\/(\w+)\.tsx$/.exec(example);
    if (!match) continue;

    const [, group, name] = match;
    const binding = file.statements
      .filter(ts.isImportDeclaration)
      .flatMap((statement) => {
        const bindings = statement.importClause?.namedBindings;
        if (!statement.moduleSpecifier.text.startsWith("@/components/") || !bindings || !ts.isNamedImports(bindings)) {
          return [];
        }
        return [...bindings.elements];
      })
      .find((element) => (element.propertyName ?? element.name).text === name);
    const imported = binding && checker.getSymbolAtLocation(binding.name);
    const declaration = imported && checker.getAliasedSymbol(imported).declarations?.find(ts.isFunctionDeclaration);
    if (!declaration) throw new Error(`${example} must import the ${name} dashboard component by name.`);

    const module = checker.getSymbolAtLocation(file);
    const preview = module && checker.getExportsOfModule(module).find((symbol) => symbol.name === "default");
    if (!preview) throw new Error(`${example} must export a default preview component.`);

    const parameter = declaration.parameters[0];
    const symbols = parameter ? checker.getPropertiesOfType(checker.getTypeAtLocation(parameter)) : [];
    const props = symbols.map((symbol) => {
      const origin = symbol.valueDeclaration ?? symbol.declarations?.[0];
      const inherited = origin ? normalizePath(origin.getSourceFile().fileName).includes("/node_modules/") : false;
      const resolved = checker.getTypeOfSymbolAtLocation(symbol, parameter);
      const type = origin?.type && !inherited
        ? origin.type.getText()
        : checker.typeToString(resolved, parameter, ts.TypeFormatFlags.NoTruncation);
      const members = origin?.type && !inherited && ts.isTypeReferenceNode(origin.type) && resolved.isUnion()
        ? resolved.types.filter((member) => !(member.flags & ts.TypeFlags.Undefined))
        : [];
      const values = members.length > 1 && members.every((member) => member.isStringLiteral())
        ? members.map((member) => JSON.stringify(member.value)).join(" | ")
        : "";

      return {
        name: symbol.name,
        type,
        values,
        required: !(symbol.flags & ts.SymbolFlags.Optional),
        description: ts.displayPartsToString(symbol.getDocumentationComment(checker)),
        inherited,
      };
    });

    entries.push({
      name,
      group,
      example: `../${example}`,
      source: normalizePath(path.relative(path.join(gallery, "../.."), declaration.getSourceFile().fileName)),
      description: ts.displayPartsToString(preview.getDocumentationComment(checker)),
      props,
    });
  }

  return entries.sort((a, b) => a.name.localeCompare(b.name));
}

export function componentApi(gallery, dashboardSource) {
  const examples = normalizePath(path.join(gallery, "examples"));
  const dashboard = normalizePath(dashboardSource);

  return {
    name: "component-api",
    configureServer(server) {
      server.watcher.add([examples, dashboard]);
    },
    resolveId(id) {
      if (id === moduleId) return resolvedId;
    },
    load(id) {
      if (id === resolvedId) {
        return `export const components = ${JSON.stringify(readComponents(gallery))};`;
      }
    },
    hotUpdate({ file, modules }) {
      if (!/\.tsx?$/.test(file) || !(file.startsWith(`${examples}/`) || file.startsWith(`${dashboard}/`))) return;
      const api = this.environment.moduleGraph.getModuleById(resolvedId);
      if (api) return [...modules, api];
    },
  };
}
