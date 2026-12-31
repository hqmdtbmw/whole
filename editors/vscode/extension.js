// Whole VS Code extension: syntax highlighting (grammar) plus a minimal
// built-in LSP client for the whole-lsp server (`whole lsp`, stdio).
//
// The client is hand-rolled over child_process stdio so the extension
// has zero npm dependencies: no vscode-languageclient to bundle or
// install. It speaks the subset of LSP the server implements:
// initialize/initialized, shutdown/exit, full-document sync
// (didOpen/didChange/didSave/didClose), publishDiagnostics, hover,
// completion, definition, formatting, document/workspace symbols,
// rename (with prepare) and code actions. `use` registry modules are
// expanded server-side for diagnostics/hover/definition.
//
// Honest limits: full sync only (whole document per change), no
// incremental edits, no semantic tokens, one server
// process per window. That is plenty for .whole files.
'use strict';

const vscode = require('vscode');
const { spawn } = require('child_process');

const SELECTOR = [{ language: 'whole' }];
const REQUEST_TIMEOUT_MS = 10000;

let client = null;
let diagnostics = null;
let output = null;
let warnedAboutServer = false;

// ---------------------------------------------------------------------------
// Minimal LSP client (Content-Length framed JSON-RPC over stdio)
// ---------------------------------------------------------------------------

class LspClient {
  constructor(command, args, cwd) {
    this.nextId = 1;
    this.pending = new Map();
    this.notificationHandlers = new Map();
    this.buffer = Buffer.alloc(0);
    this.disposed = false;
    this.process = spawn(command, args, {
      cwd: cwd || undefined,
      stdio: ['pipe', 'pipe', 'pipe'],
    });
    this.process.stdout.on('data', (chunk) => this.onData(chunk));
    this.process.stderr.on('data', (chunk) => {
      if (output) output.append(`[whole-lsp] ${chunk}`);
    });
    this.process.on('error', (err) => this.failAll(err));
    this.process.on('exit', (code) => {
      if (!this.disposed) {
        this.failAll(new Error(`whole-lsp exited with code ${code}`));
      }
    });
  }

  failAll(err) {
    for (const { reject } of this.pending.values()) reject(err);
    this.pending.clear();
    if (!warnedAboutServer) {
      warnedAboutServer = true;
      vscode.window.showWarningMessage(
        `Whole language server unavailable: ${err.message}. ` +
        'Check whole.lsp.command / whole.lsp.args (see the extension README). ' +
        'Syntax highlighting still works.');
    }
  }

  onData(chunk) {
    this.buffer = Buffer.concat([this.buffer, chunk]);
    for (;;) {
      const headerEnd = this.buffer.indexOf('\r\n\r\n');
      if (headerEnd === -1) return;
      const header = this.buffer.slice(0, headerEnd).toString('ascii');
      const match = /Content-Length:\s*(\d+)/i.exec(header);
      if (!match) { // Unrecoverable framing; drop the header and resync.
        this.buffer = this.buffer.slice(headerEnd + 4);
        continue;
      }
      const length = parseInt(match[1], 10);
      const bodyStart = headerEnd + 4;
      if (this.buffer.length < bodyStart + length) return;
      const body = this.buffer
        .slice(bodyStart, bodyStart + length).toString('utf8');
      this.buffer = this.buffer.slice(bodyStart + length);
      let message;
      try {
        message = JSON.parse(body);
      } catch (err) {
        if (output) output.appendLine(`[whole-lsp] bad JSON: ${err.message}`);
        continue;
      }
      this.dispatch(message);
    }
  }

  dispatch(message) {
    if (message.id !== undefined && this.pending.has(message.id)) {
      const { resolve, reject } = this.pending.get(message.id);
      this.pending.delete(message.id);
      if (message.error) {
        reject(new Error(message.error.message || 'LSP error'));
      } else {
        resolve(message.result);
      }
      return;
    }
    if (message.method) {
      const handler = this.notificationHandlers.get(message.method);
      if (handler) handler(message.params || {});
    }
  }

  send(message) {
    const body = Buffer.from(JSON.stringify(message), 'utf8');
    this.process.stdin.write(
      `Content-Length: ${body.length}\r\n\r\n`);
    this.process.stdin.write(body);
  }

  request(method, params) {
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`whole-lsp request timed out: ${method}`));
      }, REQUEST_TIMEOUT_MS);
      this.pending.set(id, {
        resolve: (value) => { clearTimeout(timer); resolve(value); },
        reject: (err) => { clearTimeout(timer); reject(err); },
      });
      try {
        this.send({ jsonrpc: '2.0', id, method, params });
      } catch (err) {
        this.pending.delete(id);
        clearTimeout(timer);
        reject(err);
      }
    });
  }

  notify(method, params) {
    try {
      this.send({ jsonrpc: '2.0', method, params });
    } catch (err) {
      if (output) output.appendLine(`[whole-lsp] notify failed: ${err.message}`);
    }
  }

  onNotification(method, handler) {
    this.notificationHandlers.set(method, handler);
  }

  async start(registryDir) {
    const folders = vscode.workspace.workspaceFolders;
    await this.request('initialize', {
      initializationOptions: registryDir ? { registryDir } : {},
      processId: process.pid,
      rootUri: folders && folders.length ? folders[0].uri.toString() : null,
      capabilities: {
        textDocument: {
          synchronization: { didSave: true },
          publishDiagnostics: {},
          hover: { contentFormat: ['markdown', 'plaintext'] },
          completion: { completionItem: { snippetSupport: true } },
          definition: {},
          formatting: {},
          documentSymbol: { hierarchicalDocumentSymbolSupport: true },
          rename: { prepareSupport: true },
          codeAction: {
            codeActionLiteralSupport: {
              codeActionKind: { valueSet: ['quickfix'] },
            },
          },
        },
        workspace: { symbol: {} },
      },
    });
    this.notify('initialized', {});
  }

  async dispose() {
    this.disposed = true;
    try {
      await Promise.race([
        this.request('shutdown', null),
        new Promise((resolve) => setTimeout(resolve, 1000)),
      ]);
      this.notify('exit', null);
    } catch (err) {
      // Server already gone; nothing to shut down politely.
    }
    setTimeout(() => {
      if (!this.process.killed) this.process.kill();
    }, 500).unref();
  }
}

// ---------------------------------------------------------------------------
// LSP <-> VS Code conversions
// (VS Code enum values are the LSP values minus one for both
//  CompletionItemKind and SymbolKind.)
// ---------------------------------------------------------------------------

function toRange(range) {
  return new vscode.Range(
    range.start.line, range.start.character,
    range.end.line, range.end.character);
}

function toPosition(position) {
  return { line: position.line, character: position.character };
}

function toDiagnostic(item) {
  const severity = [
    vscode.DiagnosticSeverity.Error,
    vscode.DiagnosticSeverity.Warning,
    vscode.DiagnosticSeverity.Information,
    vscode.DiagnosticSeverity.Hint,
  ][(item.severity || 1) - 1] || vscode.DiagnosticSeverity.Error;
  const diagnostic = new vscode.Diagnostic(
    toRange(item.range), item.message, severity);
  diagnostic.code = item.code;
  diagnostic.source = item.source || 'whole';
  return diagnostic;
}

function toCompletionItem(item) {
  const kind = typeof item.kind === 'number'
    ? item.kind - 1 : vscode.CompletionItemKind.Text;
  const completion = new vscode.CompletionItem(item.label, kind);
  completion.detail = item.detail;
  if (item.documentation) {
    const value = typeof item.documentation === 'string'
      ? item.documentation : item.documentation.value;
    completion.documentation = new vscode.MarkdownString(value);
  }
  if (item.insertText !== undefined) {
    completion.insertText = item.insertTextFormat === 2
      ? new vscode.SnippetString(item.insertText)
      : item.insertText;
  }
  return completion;
}

function toWorkspaceEdit(edit) {
  const result = new vscode.WorkspaceEdit();
  for (const [uri, edits] of Object.entries((edit && edit.changes) || {})) {
    for (const item of edits || []) {
      result.replace(vscode.Uri.parse(uri), toRange(item.range),
        item.newText);
    }
  }
  return result;
}

function toDocumentSymbol(symbol) {
  const result = new vscode.DocumentSymbol(
    symbol.name, symbol.detail || '',
    typeof symbol.kind === 'number' ? symbol.kind - 1
      : vscode.SymbolKind.Variable,
    toRange(symbol.range), toRange(symbol.selectionRange));
  result.children = (symbol.children || []).map(toDocumentSymbol);
  return result;
}

// ---------------------------------------------------------------------------
// Server lifecycle + document sync
// ---------------------------------------------------------------------------

function isWhole(document) {
  return document && document.languageId === 'whole';
}

function sendDidOpen(document) {
  if (!client || !isWhole(document)) return;
  client.notify('textDocument/didOpen', {
    textDocument: {
      uri: document.uri.toString(),
      languageId: 'whole',
      version: document.version,
      text: document.getText(),
    },
  });
}

async function startServer() {
  const config = vscode.workspace.getConfiguration('whole');
  if (!config.get('lsp.enabled', true)) return;
  const command = config.get('lsp.command', 'whole');
  const args = config.get('lsp.args', ['lsp']);
  let cwd = config.get('lsp.cwd', '');
  if (!cwd) {
    const folders = vscode.workspace.workspaceFolders;
    cwd = folders && folders.length ? folders[0].uri.fsPath : '';
  }
  client = new LspClient(command, args, cwd);
  client.onNotification('textDocument/publishDiagnostics', (params) => {
    if (!diagnostics || !params.uri) return;
    diagnostics.set(
      vscode.Uri.parse(params.uri),
      (params.diagnostics || []).map(toDiagnostic));
  });
  try {
    await client.start(config.get('lsp.registryDir', ''));
  } catch (err) {
    if (output) output.appendLine(`[whole-lsp] start failed: ${err.message}`);
    client = null;
    return;
  }
  for (const document of vscode.workspace.textDocuments) {
    sendDidOpen(document);
  }
}

async function stopServer() {
  if (client) {
    const old = client;
    client = null;
    await old.dispose();
  }
  if (diagnostics) diagnostics.clear();
}

async function requestOrNull(method, params) {
  if (!client) return null;
  try {
    return await client.request(method, params);
  } catch (err) {
    if (output) output.appendLine(`[whole-lsp] ${method}: ${err.message}`);
    return null;
  }
}

function documentParams(document, position) {
  const params = { textDocument: { uri: document.uri.toString() } };
  if (position) params.position = toPosition(position);
  return params;
}

// ---------------------------------------------------------------------------
// Activation
// ---------------------------------------------------------------------------

async function activate(context) {
  output = vscode.window.createOutputChannel('Whole');
  diagnostics = vscode.languages.createDiagnosticCollection('whole');
  context.subscriptions.push(output, diagnostics);

  context.subscriptions.push(
    vscode.commands.registerCommand('whole.restartLspServer', async () => {
      warnedAboutServer = false;
      await stopServer();
      await startServer();
    }),

    vscode.workspace.onDidOpenTextDocument(sendDidOpen),
    vscode.workspace.onDidChangeTextDocument((event) => {
      if (!client || !isWhole(event.document)) return;
      client.notify('textDocument/didChange', {
        textDocument: {
          uri: event.document.uri.toString(),
          version: event.document.version,
        },
        contentChanges: [{ text: event.document.getText() }],
      });
    }),
    vscode.workspace.onDidSaveTextDocument((document) => {
      if (!client || !isWhole(document)) return;
      client.notify('textDocument/didSave', {
        textDocument: { uri: document.uri.toString() },
        text: document.getText(),
      });
    }),
    vscode.workspace.onDidCloseTextDocument((document) => {
      if (!isWhole(document)) return;
      if (diagnostics) diagnostics.delete(document.uri);
      if (client) {
        client.notify('textDocument/didClose', {
          textDocument: { uri: document.uri.toString() },
        });
      }
    }),
    vscode.workspace.onDidChangeConfiguration(async (event) => {
      if (event.affectsConfiguration('whole.lsp')) {
        warnedAboutServer = false;
        await stopServer();
        await startServer();
      }
    }),

    vscode.languages.registerHoverProvider(SELECTOR, {
      async provideHover(document, position) {
        const result = await requestOrNull(
          'textDocument/hover', documentParams(document, position));
        if (!result || !result.contents) return null;
        const value = typeof result.contents === 'string'
          ? result.contents : result.contents.value;
        return new vscode.Hover(
          new vscode.MarkdownString(value),
          result.range ? toRange(result.range) : undefined);
      },
    }),

    vscode.languages.registerCompletionItemProvider(SELECTOR, {
      async provideCompletionItems(document, position) {
        const result = await requestOrNull(
          'textDocument/completion', documentParams(document, position));
        const items = Array.isArray(result) ? result
          : (result && result.items) || [];
        return items.map(toCompletionItem);
      },
    }, ':', ' ', '[', ','),

    vscode.languages.registerDefinitionProvider(SELECTOR, {
      async provideDefinition(document, position) {
        const result = await requestOrNull(
          'textDocument/definition', documentParams(document, position));
        if (!result) return null;
        const locations = Array.isArray(result) ? result : [result];
        return locations.map((location) => new vscode.Location(
          vscode.Uri.parse(location.uri), toRange(location.range)));
      },
    }),

    vscode.languages.registerDocumentFormattingEditProvider(SELECTOR, {
      async provideDocumentFormattingEdits(document, options) {
        const result = await requestOrNull('textDocument/formatting', {
          textDocument: { uri: document.uri.toString() },
          options: {
            tabSize: options.tabSize,
            insertSpaces: options.insertSpaces,
          },
        });
        return (result || []).map((edit) => vscode.TextEdit.replace(
          toRange(edit.range), edit.newText));
      },
    }),

    vscode.languages.registerDocumentSymbolProvider(SELECTOR, {
      async provideDocumentSymbols(document) {
        const result = await requestOrNull(
          'textDocument/documentSymbol', documentParams(document));
        return (result || []).map(toDocumentSymbol);
      },
    }),

    vscode.languages.registerWorkspaceSymbolProvider({
      async provideWorkspaceSymbols(query) {
        const result = await requestOrNull(
          'workspace/symbol', { query: query || '' });
        return (result || []).map((symbol) => new vscode.SymbolInformation(
          symbol.name,
          typeof symbol.kind === 'number' ? symbol.kind - 1
            : vscode.SymbolKind.Variable,
          symbol.containerName || '',
          new vscode.Location(vscode.Uri.parse(symbol.location.uri),
            toRange(symbol.location.range))));
      },
    }),

    vscode.languages.registerRenameProvider(SELECTOR, {
      async prepareRename(document, position) {
        const result = await requestOrNull(
          'textDocument/prepareRename', documentParams(document, position));
        if (!result) return null;
        return {
          range: toRange(result.range || result),
          placeholder: result.placeholder,
        };
      },
      async provideRenameEdits(document, position, newName) {
        const result = await requestOrNull('textDocument/rename', {
          ...documentParams(document, position), newName,
        });
        return result ? toWorkspaceEdit(result) : null;
      },
    }),

    vscode.languages.registerCodeActionsProvider(SELECTOR, {
      async provideCodeActions(document, range, context) {
        const result = await requestOrNull('textDocument/codeAction', {
          textDocument: { uri: document.uri.toString() },
          range: {
            start: toPosition(range.start), end: toPosition(range.end),
          },
          context: {
            diagnostics: (context.diagnostics || []).map((item) => ({
              range: {
                start: toPosition(item.range.start),
                end: toPosition(item.range.end),
              },
              severity: item.severity + 1,
              code: item.code, source: item.source, message: item.message,
            })),
          },
        });
        return (result || []).map((action) => {
          const codeAction = new vscode.CodeAction(
            action.title, vscode.CodeActionKind.QuickFix);
          if (action.edit) codeAction.edit = toWorkspaceEdit(action.edit);
          if (action.diagnostics) {
            codeAction.diagnostics = action.diagnostics.map(toDiagnostic);
          }
          return codeAction;
        });
      },
    }, { providedCodeActionKinds: [vscode.CodeActionKind.QuickFix] }),
  );

  await startServer();
}

async function deactivate() {
  await stopServer();
}

module.exports = { activate, deactivate };
