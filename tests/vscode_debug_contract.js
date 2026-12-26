// Exercise the extension's registration boundary, not a substitute for running the editor.
const assert = require("node:assert/strict");
const path = require("node:path");
const extension = path.resolve(__dirname, "../editors/vscode");
const manifest = require(path.join(extension, "package.json"));
const { registerDebugging } = require(path.join(extension, "debugging"));
const [file, ...command] = process.argv.slice(2);
const type = "plain";
const contribution = manifest.contributes.debuggers.find(item => item.type === type);
assert.deepEqual(contribution.initialConfigurations[0], {
  name: "Plain: current file", type, request: "launch", program: "${file}",
});
assert.ok(manifest.activationEvents.includes("onDebugResolve:plain"));
assert.deepEqual(manifest.contributes.breakpoints, [{ language: type }]);
assert.deepEqual(manifest.contributes.configuration.properties["plain.debugCommand"].default, ["plain", "dap"]);

let provider, factory, configured = command;
const doc = { languageId: type, uri: { scheme: "file", fsPath: file } };
const context = { subscriptions: [] };
const vscode = {
  window: { activeTextEditor: { document: doc }, showErrorMessage() {} },
  workspace: { isTrusted: true, getConfiguration: () => ({ get: () => configured }) },
  debug: {
    registerDebugConfigurationProvider(t, p) { assert.equal(t, type); provider = p; return { dispose() {} }; },
    registerDebugAdapterDescriptorFactory(t, f) { assert.equal(t, type); factory = f; return { dispose() {} }; },
  },
  DebugAdapterExecutable: class { constructor(command, args) { this.command = command; this.args = args; } },
};
registerDebugging(vscode, context);
assert.equal(context.subscriptions.length, 2);
const launch = provider.resolveDebugConfiguration(undefined, {});
assert.equal(launch.program, file);
assert.equal(launch.request, "launch");
assert.equal(provider.resolveDebugConfiguration(undefined, launch), launch);
const descriptor = factory.createDebugAdapterDescriptor({});
for (const bad of [null, [], [""], [" "], ["compiler", 2], ["compiler", "a\0b"]]) {
  configured = bad;
  assert.throws(() => factory.createDebugAdapterDescriptor({}), /plain.debugCommand/);
}
doc.uri.scheme = "untitled";
assert.equal(provider.resolveDebugConfiguration(undefined, {}), undefined);
vscode.workspace.isTrusted = false;
assert.equal(provider.resolveDebugConfiguration(undefined, launch), undefined);
assert.throws(() => factory.createDebugAdapterDescriptor({}), /trusted workspace/);
process.stdout.write(JSON.stringify({ launch, command: [descriptor.command, ...descriptor.args] }));
