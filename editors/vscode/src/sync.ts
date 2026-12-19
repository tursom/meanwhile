import * as path from 'node:path';
import * as vscode from 'vscode';
import {
  DidChangeTextDocumentNotification, DidChangeWatchedFilesNotification, DidCloseTextDocumentNotification,
  FileChangeType,
  DidOpenTextDocumentNotification, DidSaveTextDocumentNotification, LanguageClient,
} from 'vscode-languageclient/node';
import { candidate, contained, folder, Folder, packageInput } from './folders';

export const language = 'meanwhile-mw';
// Match the exact manifest filename without taking over TOML associations.
export const selector = [{ scheme: 'file', language }, { scheme: 'untitled', language },
  { scheme: 'file', pattern: '**/pack.toml' }];

export function readFolders(): Folder[] {
  return (vscode.workspace.workspaceFolders ?? []).filter(f => f.uri.scheme === 'file').map(f => {
    const config = vscode.workspace.getConfiguration('meanwhile', f.uri);
    return folder(f.uri.toString(), config.get('packRoots'), config.get('dependencyFiles'));
  });
}

// getWorkspaceFolder chooses the deepest root. Never import a nested folder's
// buffers or file events using the enclosing folder's configuration.
export function dependencyRoot(folders: Folder[], uri: vscode.Uri): string | undefined {
  if (uri.scheme !== 'file') return;
  const root = vscode.workspace.getWorkspaceFolder(uri)?.uri;
  if (!root) return;
  const config = folders.find(f => f.uri === root.toString());
  if (config && candidate(config, path.relative(root.fsPath, uri.fsPath))) return root.fsPath;
  // Standalone file entries can also have a local manifest and siblings.
  if ((packageInput(uri.fsPath) || path.basename(uri.fsPath) === 'blueprint.yaml') &&
      vscode.workspace.textDocuments.some(doc => doc.uri.scheme === 'file' && packageInput(doc.uri.fsPath)
        && path.dirname(doc.uri.fsPath) === path.dirname(uri.fsPath))) return root.fsPath;
}

// Full sync is already debounced by mw-lsp. Do not add the client's 250 ms
// Full-change delay, or a quick F12/check could race a dependency edit.
export function change(client: LanguageClient, doc: vscode.TextDocument): Promise<void> {
  return client.sendNotification(DidChangeTextDocumentNotification.type,
    client.code2ProtocolConverter.asChangeTextDocumentParams(doc));
}

// String glob watchers only cover workspace folders. For files opened outside
// them, watch just the direct siblings while there is a local package entry.
export function watchStandalone(client: LanguageClient): vscode.Disposable {
  const watchers = new Map<string, vscode.FileSystemWatcher>();
  function refresh() {
    const directories = new Set(vscode.workspace.textDocuments
      .filter(doc => doc.uri.scheme === 'file' && packageInput(doc.uri.fsPath)
        && !vscode.workspace.getWorkspaceFolder(doc.uri))
      .map(doc => path.dirname(doc.uri.fsPath)));
    for (const [dir, watcher] of watchers) {
      if (directories.has(dir)) continue;
      watcher.dispose();
      watchers.delete(dir);
    }
    for (const dir of directories) {
      if (watchers.has(dir)) continue;
      const pattern = new vscode.RelativePattern(dir, '{pack.toml,*.mw,blueprint.yaml}');
      const watcher = vscode.workspace.createFileSystemWatcher(pattern);
      const notify = (type: FileChangeType) => (uri: vscode.Uri) => {
        void client.sendNotification(DidChangeWatchedFilesNotification.type,
          { changes: [{ type, uri: uri.toString() }] }).catch(error => client.error('同步包目录失败', error));
      };
      watcher.onDidCreate(notify(FileChangeType.Created));
      watcher.onDidChange(notify(FileChangeType.Changed));
      watcher.onDidDelete(notify(FileChangeType.Deleted));
      watchers.set(dir, watcher);
    }
  }
  refresh();
  return vscode.Disposable.from(vscode.workspace.onDidOpenTextDocument(refresh),
    vscode.workspace.onDidCloseTextDocument(refresh),
    new vscode.Disposable(() => { for (const watcher of watchers.values()) watcher.dispose(); }));
}

// Keep YAML/JSON outside the document selector: they are overlays, never
// targets for our completion, hover, signature, symbol or definition providers.
export function syncDependencies(client: LanguageClient, folders: Folder[]): vscode.Disposable {
  const open = new Set<vscode.TextDocument>();
  const converter = client.code2ProtocolConverter;
  function send(promise: Promise<void>) {
    promise.catch(error => client.error('同步蓝图依赖失败', error));
  }
  function opened(doc: vscode.TextDocument) {
    if (doc.languageId === language || !/\.(yaml|yml|json)$/.test(doc.uri.path)) return;
    const root = dependencyRoot(folders, doc.uri);
    if (!root || !contained(root, doc.uri.fsPath)) return;
    open.add(doc);
    send(client.sendNotification(DidOpenTextDocumentNotification.type, converter.asOpenTextDocumentParams(doc)));
  }
  vscode.workspace.textDocuments.forEach(opened);
  return vscode.Disposable.from(
    vscode.workspace.onDidOpenTextDocument(opened),
    vscode.workspace.onDidChangeTextDocument(e => {
      if (open.has(e.document) && e.contentChanges.length) send(change(client, e.document));
    }),
    vscode.workspace.onDidSaveTextDocument(doc => {
      if (open.has(doc)) send(client.sendNotification(DidSaveTextDocumentNotification.type,
        converter.asSaveTextDocumentParams(doc, false)));
    }),
    vscode.workspace.onDidCloseTextDocument(doc => {
      if (open.delete(doc)) send(client.sendNotification(DidCloseTextDocumentNotification.type,
        converter.asCloseTextDocumentParams(doc)));
    }),
  );
}
