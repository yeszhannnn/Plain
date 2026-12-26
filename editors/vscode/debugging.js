// VS Code owns the stdio adapter process and its disconnect lifecycle.
function registerDebugging(vscode, context) {
  const provider = {
    resolveDebugConfiguration(_folder, config) {
      if (!vscode.workspace.isTrusted) {
        vscode.window.showErrorMessage("Plain debugging requires a trusted workspace.");
        return undefined;
      }
      if (config.type || config.request || config.name) return config;
      const doc = vscode.window.activeTextEditor?.document;
      if (doc?.languageId !== "plain" || doc.uri.scheme !== "file") return undefined;
      return { type: "plain", request: "launch", name: "Plain: current file", program: doc.uri.fsPath };
    },
  };
  const factory = {
    createDebugAdapterDescriptor(debug) {
      if (!vscode.workspace.isTrusted) throw new Error("Plain debugging requires a trusted workspace.");
      const command = vscode.workspace.getConfiguration("plain", debug.workspaceFolder?.uri).get("debugCommand");
      if (!Array.isArray(command) || !command.length ||
          command.some(arg => typeof arg !== "string" || arg.includes("\0")) || !command[0].trim()) {
        throw new Error("Set plain.debugCommand to an executable followed by separate arguments.");
      }
      return new vscode.DebugAdapterExecutable(command[0], command.slice(1));
    },
  };
  context.subscriptions.push(vscode.debug.registerDebugConfigurationProvider("plain", provider));
  context.subscriptions.push(vscode.debug.registerDebugAdapterDescriptorFactory("plain", factory));
}

module.exports = { registerDebugging };
